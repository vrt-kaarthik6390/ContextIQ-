"""ASGI middleware for request IDs, security headers, size limits, and per-user rate limits."""

from __future__ import annotations

import asyncio
import json
import math
import time
import uuid
from collections import defaultdict, deque

import structlog
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.observability.metrics import record_http_request

logger = structlog.get_logger("contextiq.http")
REQUEST_ID_HEADER = b"x-request-id"

_DEFAULT_SECURITY_HEADERS: list[tuple[bytes, bytes]] = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (b"permissions-policy", b"geolocation=(), microphone=(), camera=()"),
]


class _PayloadTooLargeError(Exception):
    """Internal signal raised when streaming HTTP request body exceeds limit."""


class RequestIDMiddleware:
    """Ensure every HTTP request has an X-Request-ID header and bound log context."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        incoming_id = headers.get(REQUEST_ID_HEADER, b"").decode("latin-1").strip()
        request_id = incoming_id or uuid.uuid4().hex

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        start = time.perf_counter()
        status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                raw_headers: list[tuple[bytes, bytes]] = [
                    (k, v) for k, v in message.get("headers", []) if k.lower() != REQUEST_ID_HEADER
                ]
                raw_headers.append((REQUEST_ID_HEADER, request_id.encode("latin-1")))
                message["headers"] = raw_headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            elapsed_s = time.perf_counter() - start
            duration_ms = round(elapsed_s * 1000, 2)
            record_http_request(
                str(scope.get("method", "GET")),
                str(scope.get("path", "/")),
                status_code,
                elapsed_s,
            )
            logger.info(
                "http_request",
                method=scope.get("method", ""),
                path=scope.get("path", ""),
                status_code=status_code,
                duration_ms=duration_ms,
            )
            structlog.contextvars.clear_contextvars()


class SecurityHeadersMiddleware:
    """Attach hardened HTTP security headers and no-store cache headers on API responses."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))

        async def send_with_security_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers", []))
                existing = {k.lower() for k, _ in raw_headers}
                for key, value in _DEFAULT_SECURITY_HEADERS:
                    if key not in existing:
                        raw_headers.append((key, value))
                if path.startswith("/api/") and b"cache-control" not in existing:
                    raw_headers.append((b"cache-control", b"no-store"))
                message["headers"] = raw_headers
            await send(message)

        await self.app(scope, receive, send_with_security_headers)


class RequestSizeLimitMiddleware:
    """Enforce bounded HTTP request payload sizes (HTTP 413 on overshoot)."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_bytes: int = 2_097_152,
        path_overrides: dict[str, int] | None = None,
    ) -> None:
        self.app = app
        self.max_bytes = max(1024, max_bytes)
        self.path_overrides = path_overrides or {}

    def _limit_for_path(self, path: str) -> int:
        for prefix, limit in self.path_overrides.items():
            if path.startswith(prefix):
                return max(1024, limit)
        return self.max_bytes

    @staticmethod
    async def _send_413(send: Send, limit: int) -> None:
        body = json.dumps(
            {"detail": f"Request payload exceeds limit of {limit} bytes"}
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        limit = self._limit_for_path(path)
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        raw_len = headers.get(b"content-length")
        if raw_len is not None:
            try:
                content_length = int(raw_len.decode("ascii").strip())
            except ValueError:
                content_length = -1
            if content_length > limit:
                await self._send_413(send, limit)
                return

        received_bytes = 0
        response_started = False

        async def checked_receive() -> Message:
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                received_bytes += len(chunk)
                if received_bytes > limit:
                    raise _PayloadTooLargeError()
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, checked_receive, tracked_send)
        except _PayloadTooLargeError:
            if not response_started:
                await self._send_413(send, limit)


class PerUserRateLimiter:
    """Async sliding-window per-user rate limiter returning Retry-After seconds."""

    def __init__(self, *, requests_per_minute: int = 30, window_seconds: float = 60.0) -> None:
        self.requests_per_minute = max(1, requests_per_minute)
        self.window_seconds = float(window_seconds)
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()

    async def check(self, user_key: str) -> tuple[bool, int]:
        """Record a hit if below quota; otherwise return `(False, retry_after_seconds)`."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        async with self._lock:
            bucket = self._hits[user_key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.requests_per_minute:
                oldest = bucket[0]
                retry_after = max(1, math.ceil((oldest + self.window_seconds) - now))
                return False, retry_after
            bucket.append(now)
            return True, 0

    def reset(self) -> None:
        """Clear all recorded rate-limit windows (useful in tests)."""
        self._hits.clear()
