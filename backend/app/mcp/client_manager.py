"""Managed MCP client session lifecycle, tool caching, permissions, and retries."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from typing import Any

import httpx2
import structlog
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

from app.mcp.exceptions import (
    McpConnectionError,
    McpPermissionDenied,
    McpToolError,
)
from app.mcp.models import (
    McpServerRuntimeConfig,
    McpServerTestResult,
    McpToolInfo,
    ToolResult,
)
from app.mcp.normalizer import to_tool_result
from app.mcp.permissions import check_tool_permission, is_read_only_tool_name

logger = structlog.get_logger("contextiq.mcp")


def _build_auth_headers(config: McpServerRuntimeConfig) -> dict[str, str]:
    headers = dict(config.headers or {})
    if config.auth_type == "bearer" and config.auth_token:
        headers["Authorization"] = f"Bearer {config.auth_token}"
    return headers


class _ManagedSession:
    """Owns a single MCP transport + ClientSession inside one dedicated asyncio Task."""

    def __init__(self, config: McpServerRuntimeConfig, fingerprint: str) -> None:
        self.config = config
        self.fingerprint = fingerprint
        self.server_info: dict[str, Any] = {}
        self.closed = False
        self._queue: asyncio.Queue[tuple[str, Any, asyncio.Future[Any]] | None] = asyncio.Queue()
        self._ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._task = asyncio.create_task(
            self._run(),
            name=f"mcp-session-{config.name}",
        )

    async def wait_ready(self, timeout_seconds: float) -> None:
        """Wait until the MCP initialize handshake completes."""
        try:
            await asyncio.wait_for(asyncio.shield(self._ready), timeout=timeout_seconds)
        except TimeoutError as exc:
            await self.close()
            raise McpConnectionError(
                f"Timed out connecting to MCP server '{self.config.name}'"
            ) from exc

    async def request(self, op: str, payload: Any = None) -> Any:
        """Send an operation to the session runner task and await its response."""
        if self.closed or self._task.done():
            raise McpConnectionError(f"MCP session for '{self.config.name}' is closed")
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        await self._queue.put((op, payload, fut))
        return await fut

    async def _run(self) -> None:
        try:
            async with contextlib.AsyncExitStack() as stack:
                if self.config.transport == "stdio":
                    if not self.config.command:
                        raise McpConnectionError(
                            f"MCP stdio server '{self.config.name}' requires command"
                        )
                    env = {**os.environ, **self.config.env} if self.config.env else None
                    params = StdioServerParameters(
                        command=self.config.command,
                        args=self.config.args,
                        env=env,
                    )
                    read_s, write_s = await stack.enter_async_context(stdio_client(params))
                elif self.config.transport == "streamable_http":
                    if not self.config.url:
                        raise McpConnectionError(
                            f"MCP streamable_http server '{self.config.name}' requires url"
                        )
                    headers = _build_auth_headers(self.config)
                    http_client = await stack.enter_async_context(
                        httpx2.AsyncClient(
                            headers=headers,
                            timeout=self.config.timeout_seconds,
                        )
                    )
                    read_s, write_s = await stack.enter_async_context(
                        streamable_http_client(self.config.url, http_client=http_client)
                    )
                elif self.config.transport == "sse":
                    if not self.config.url:
                        raise McpConnectionError(
                            f"MCP sse server '{self.config.name}' requires url"
                        )
                    headers = _build_auth_headers(self.config)
                    read_s, write_s = await stack.enter_async_context(
                        sse_client(
                            self.config.url,
                            headers=headers,
                            timeout=self.config.timeout_seconds,
                        )
                    )
                else:
                    raise McpConnectionError(f"Unsupported MCP transport '{self.config.transport}'")

                session = await stack.enter_async_context(ClientSession(read_s, write_s))
                init_result = await session.initialize()
                if init_result.server_info:
                    self.server_info = {
                        "name": init_result.server_info.name,
                        "version": init_result.server_info.version,
                    }
                if not self._ready.done():
                    self._ready.set_result(None)

                while True:
                    item = await self._queue.get()
                    if item is None:
                        break
                    op, payload, fut = item
                    if fut.cancelled():
                        continue
                    try:
                        if op == "list_tools":
                            res = await session.list_tools()
                            fut.set_result(res)
                        elif op == "call_tool":
                            tool_name, args = payload
                            res = await session.call_tool(tool_name, args)
                            fut.set_result(res)
                        elif op == "ping":
                            await session.send_ping()
                            fut.set_result(True)
                        else:
                            fut.set_exception(McpToolError(f"Unknown MCP op '{op}'"))
                    except BaseException as exc:
                        if not fut.done():
                            fut.set_exception(
                                McpConnectionError(
                                    f"MCP session '{self.config.name}' error: {type(exc).__name__}"
                                )
                            )
                        raise
        except asyncio.CancelledError:
            if not self._ready.done():
                self._ready.set_exception(
                    McpConnectionError(f"MCP session '{self.config.name}' cancelled")
                )
        except Exception as exc:
            err = McpConnectionError(
                f"MCP connection error on '{self.config.name}': {type(exc).__name__}"
            )
            if not self._ready.done():
                self._ready.set_exception(err)
            while not self._queue.empty():
                pending = self._queue.get_nowait()
                if pending is not None and not pending[2].done():
                    pending[2].set_exception(err)
        finally:
            self.closed = True

    async def close(self) -> None:
        """Close the managed MCP session cleanly inside its owning task."""
        self.closed = True
        if not self._task.done():
            await self._queue.put(None)
            try:
                await asyncio.wait_for(self._task, timeout=3.0)
            except TimeoutError:
                self._task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._task


class McpClientManager:
    """Manages lazy MCP sessions, tool discovery cache, permissions, and retries."""

    def __init__(
        self,
        tool_cache_ttl_seconds: float = 300.0,
        max_connect_retries: int = 2,
    ) -> None:
        self.tool_cache_ttl_seconds = tool_cache_ttl_seconds
        self.max_connect_retries = max_connect_retries
        self._sessions: dict[str, _ManagedSession] = {}
        self._tool_cache: dict[str, tuple[float, list[McpToolInfo]]] = {}
        self._lock = asyncio.Lock()

    def _fingerprint(self, config: McpServerRuntimeConfig) -> str:
        payload = {
            "transport": config.transport,
            "command": config.command,
            "args": config.args,
            "url": config.url,
            "auth_type": config.auth_type,
            "auth_token": config.auth_token,
            "headers": config.headers,
            "env": config.env,
            "timeout_seconds": config.timeout_seconds,
            "enabled": config.enabled,
        }
        return json.dumps(payload, sort_keys=True)

    async def _get_or_connect(self, config: McpServerRuntimeConfig) -> _ManagedSession:
        if not config.enabled:
            raise McpConnectionError(f"MCP server '{config.name}' is disabled")

        fp = self._fingerprint(config)
        async with self._lock:
            existing = self._sessions.get(config.id)
            if existing is not None and not existing.closed and existing.fingerprint == fp:
                return existing
            if existing is not None:
                await existing.close()
                self._sessions.pop(config.id, None)

        last_exc: Exception | None = None
        for attempt in range(self.max_connect_retries + 1):
            session = _ManagedSession(config=config, fingerprint=fp)
            try:
                await session.wait_ready(config.timeout_seconds)
                async with self._lock:
                    self._sessions[config.id] = session
                return session
            except McpConnectionError as exc:
                last_exc = exc
                await session.close()
                if attempt < self.max_connect_retries:
                    await asyncio.sleep(0.15 * (2**attempt))

        raise McpConnectionError(f"Unable to connect to MCP server '{config.name}': {last_exc}")

    async def disconnect(self, server_id: str) -> None:
        """Close and remove any cached session and tool cache for a server."""
        async with self._lock:
            session = self._sessions.pop(server_id, None)
            self._tool_cache.pop(server_id, None)
        if session is not None:
            await session.close()

    async def close_all(self) -> None:
        """Gracefully close all open MCP sessions."""
        async with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            self._tool_cache.clear()
        for session in sessions:
            await session.close()

    async def test_connection(self, config: McpServerRuntimeConfig) -> McpServerTestResult:
        """Connect, initialize, and list tools on an MCP server."""
        start = time.perf_counter()
        tools = await self.list_tools(config, force_refresh=True)
        session = self._sessions.get(config.id)
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return McpServerTestResult(
            ok=True,
            server_name=config.name,
            transport=config.transport,
            latency_ms=latency_ms,
            tool_count=len(tools),
            server_info=session.server_info if session else {},
        )

    async def list_tools(
        self,
        config: McpServerRuntimeConfig,
        force_refresh: bool = False,
    ) -> list[McpToolInfo]:
        """Discover tools on an MCP server with TTL caching."""
        now_mono = time.monotonic()
        if not force_refresh and config.id in self._tool_cache:
            cached_at, cached_tools = self._tool_cache[config.id]
            if now_mono - cached_at < self.tool_cache_ttl_seconds:
                return cached_tools

        session = await self._get_or_connect(config)
        try:
            raw_list = await asyncio.wait_for(
                session.request("list_tools"),
                timeout=config.timeout_seconds,
            )
        except TimeoutError as exc:
            await self.disconnect(config.id)
            raise McpConnectionError(f"Timed out listing tools on '{config.name}'") from exc

        allowed_set = {t.strip() for t in config.allowed_tools if t.strip()}
        denied_set = {t.strip() for t in config.denied_tools if t.strip()}
        tools: list[McpToolInfo] = []
        for tool in raw_list.tools:
            allowed = (
                tool.name in allowed_set
                and tool.name not in denied_set
                and is_read_only_tool_name(tool.name)
            )
            tools.append(
                McpToolInfo(
                    name=tool.name,
                    description=tool.description,
                    input_schema=dict(tool.input_schema or {}),
                    allowed=allowed,
                )
            )

        self._tool_cache[config.id] = (now_mono, tools)
        return tools

    async def invoke_tool(
        self,
        config: McpServerRuntimeConfig,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        max_retries: int = 1,
        timeout_seconds: float | None = None,
    ) -> ToolResult:
        """Invoke an allowlisted MCP tool with timeout, transient retry, and audit logging."""
        args = dict(arguments or {})
        arg_keys = sorted(args.keys())
        effective_timeout = timeout_seconds or config.timeout_seconds
        start = time.perf_counter()

        try:
            check_tool_permission(
                server_name=config.name,
                tool_name=tool_name,
                allowed_tools=config.allowed_tools,
                denied_tools=config.denied_tools,
            )
        except McpPermissionDenied:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            logger.warning(
                "mcp_tool_invocation",
                server=config.name,
                tool=tool_name,
                arg_keys=arg_keys,
                duration_ms=duration_ms,
                outcome="denied",
            )
            raise

        last_exc: Exception | None = None
        for attempt in range(max_retries + 1):
            try:
                session = await self._get_or_connect(config)
                raw_result = await asyncio.wait_for(
                    session.request("call_tool", (tool_name, args)),
                    timeout=effective_timeout,
                )
            except TimeoutError as exc:
                await self.disconnect(config.id)
                duration_ms = round((time.perf_counter() - start) * 1000, 2)
                logger.warning(
                    "mcp_tool_invocation",
                    server=config.name,
                    tool=tool_name,
                    arg_keys=arg_keys,
                    duration_ms=duration_ms,
                    outcome="timeout",
                )
                raise McpToolError(
                    f"MCP tool '{tool_name}' on '{config.name}' timed out "
                    f"after {effective_timeout}s"
                ) from exc
            except McpConnectionError as exc:
                last_exc = exc
                await self.disconnect(config.id)
                if attempt < max_retries:
                    await asyncio.sleep(0.15 * (2**attempt))
                    continue
                duration_ms = round((time.perf_counter() - start) * 1000, 2)
                logger.warning(
                    "mcp_tool_invocation",
                    server=config.name,
                    tool=tool_name,
                    arg_keys=arg_keys,
                    duration_ms=duration_ms,
                    outcome="connection_error",
                )
                raise

            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            tool_result = to_tool_result(
                server_name=config.name,
                tool_name=tool_name,
                raw_result=raw_result,
                elapsed_ms=duration_ms,
            )
            if tool_result.is_error:
                logger.warning(
                    "mcp_tool_invocation",
                    server=config.name,
                    tool=tool_name,
                    arg_keys=arg_keys,
                    duration_ms=duration_ms,
                    outcome="tool_error",
                )
                raise McpToolError(tool_result.text or f"MCP tool '{tool_name}' returned an error")

            logger.info(
                "mcp_tool_invocation",
                server=config.name,
                tool=tool_name,
                arg_keys=arg_keys,
                duration_ms=duration_ms,
                outcome="ok",
            )
            return tool_result

        raise McpConnectionError(f"MCP tool '{tool_name}' failed after retries: {last_exc}")
