"""Rate limiting, exponential 429 backoff, per-question call budget, and disk cache."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import deque
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import structlog

from app.llm.base import LLMClient, LLMMessage, LLMResponse, TModel, ToolDefinition
from app.llm.exceptions import LLMProviderError, LLMQuotaExceeded
from app.security.pii import redact_pii_text

logger = structlog.get_logger("contextiq.llm.middleware")


class QuestionCallBudget:
    """Tracks LLM invocations within a single user-question scope via ContextVar."""

    def __init__(self, max_calls: int = 4) -> None:
        self.max_calls = max(1, max_calls)
        self.calls_used = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0

    def consume(self, *, provider: str) -> None:
        """Increment call count or raise LLMQuotaExceeded if per-question budget exhausted."""
        if self.calls_used >= self.max_calls:
            raise LLMQuotaExceeded(
                f"Per-question LLM call budget exhausted ({self.max_calls} max calls).",
                provider=provider,
            )
        self.calls_used += 1

    def record_usage(self, prompt_tokens: int, completion_tokens: int) -> None:
        """Accumulate observed token usage for end-of-question reporting."""
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens


_active_budget: ContextVar[QuestionCallBudget | None] = ContextVar(
    "contextiq_llm_question_budget",
    default=None,
)


class question_budget_scope:
    """Async context manager binding a fresh QuestionCallBudget to current task."""

    def __init__(self, max_calls: int = 4) -> None:
        self.budget = QuestionCallBudget(max_calls=max_calls)
        self._token: Any = None

    def __enter__(self) -> QuestionCallBudget:
        self._token = _active_budget.set(self.budget)
        return self.budget

    def __exit__(self, *_args: object) -> None:
        if self._token is not None:
            _active_budget.reset(self._token)


def get_active_budget() -> QuestionCallBudget | None:
    """Return currently active QuestionCallBudget if inside a scope."""
    return _active_budget.get()


class SlidingWindowRateLimiter:
    """Client-side requests-per-minute (RPM) limiter honoring free-tier quotas."""

    def __init__(self, requests_per_minute: int) -> None:
        self.rpm = requests_per_minute
        self._timestamps: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Wait until another request fits cleanly within the rolling 60s window."""
        if self.rpm <= 0:
            return
        while True:
            async with self._lock:
                now = time.monotonic()
                cutoff = now - 60.0
                while self._timestamps and self._timestamps[0] <= cutoff:
                    self._timestamps.popleft()
                if len(self._timestamps) < self.rpm:
                    self._timestamps.append(now)
                    return
                wait_for = max(0.05, 60.0 - (now - self._timestamps[0]))
            await asyncio.sleep(wait_for)


class DiskResponseCache:
    """On-disk JSON response cache keyed by provider, model, schema, and prompt hash."""

    def __init__(self, cache_dir: str | Path, enabled: bool = True) -> None:
        self.enabled = enabled
        self.cache_dir = Path(cache_dir)
        if self.enabled:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def build_key(
        *,
        provider: str,
        model: str,
        messages: list[LLMMessage],
        schema_name: str | None,
        temperature: float,
    ) -> str:
        """Build deterministic SHA-256 cache key."""
        payload = {
            "provider": provider,
            "model": model,
            "messages": [m.model_dump() for m in messages],
            "schema": schema_name,
            "temperature": round(temperature, 4),
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get(self, key: str) -> LLMResponse | None:
        """Read cached response or return None."""
        if not self.enabled:
            return None
        path = self.cache_dir / f"{key}.json"
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            resp = LLMResponse.model_validate(data)
            resp.cached = True
            return resp
        except Exception:
            return None

    def set(self, key: str, response: LLMResponse) -> None:
        """Persist normalized LLM response to disk."""
        if not self.enabled:
            return
        path = self.cache_dir / f"{key}.json"
        path.write_text(
            json.dumps(response.model_dump(mode="json"), separators=(",", ":")),
            encoding="utf-8",
        )


class InstrumentedLLMClient(LLMClient):
    """Wraps any LLMClient with caching, rate limiting, 429 backoff, and call budgeting."""

    def __init__(
        self,
        inner: LLMClient,
        *,
        requests_per_minute: int = 10,
        max_retries: int = 3,
        base_backoff_seconds: float = 1.0,
        cache: DiskResponseCache | None = None,
    ) -> None:
        self.inner = inner
        self.limiter = SlidingWindowRateLimiter(requests_per_minute)
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self.cache = cache or DiskResponseCache("/tmp/contextiq_llm_cache", enabled=False)

    @property
    def provider_name(self) -> str:
        return self.inner.provider_name

    @property
    def model_name(self) -> str:
        return self.inner.model_name

    @staticmethod
    def _scrub_messages(messages: list[LLMMessage]) -> list[LLMMessage]:
        """Strip PII tokens from outgoing prompts before any LLM call or cache entry."""
        return [
            m.model_copy(update={"content": redact_pii_text(m.content)})
            for m in messages
        ]

    async def complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1024,
        tools: list[ToolDefinition] | None = None,
    ) -> LLMResponse:
        """Execute chat completion with cache, budget, rate limiting, and retry/backoff."""
        messages = self._scrub_messages(messages)
        cache_key = DiskResponseCache.build_key(
            provider=self.provider_name,
            model=self.model_name,
            messages=messages,
            schema_name=None,
            temperature=temperature,
        )
        cached = self.cache.get(cache_key)
        if cached is not None:
            logger.info(
                "llm_call",
                provider=self.provider_name,
                model=self.model_name,
                cached=True,
                prompt_tokens=0,
                completion_tokens=0,
            )
            return cached

        budget = get_active_budget()
        if budget is not None:
            budget.consume(provider=self.provider_name)

        response = await self._execute_with_retry(
            lambda: self.inner.complete(
                messages, temperature=temperature, max_tokens=max_tokens, tools=tools
            )
        )
        if budget is not None:
            budget.record_usage(response.usage.prompt_tokens, response.usage.completion_tokens)
        self.cache.set(cache_key, response)
        logger.info(
            "llm_call",
            provider=self.provider_name,
            model=self.model_name,
            cached=False,
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
            total_tokens=response.usage.total_tokens,
        )
        return response

    async def complete_structured(
        self,
        messages: list[LLMMessage],
        response_model: type[TModel],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        """Execute structured completion with caching, budget, rate limit, and retry."""
        messages = self._scrub_messages(messages)
        cache_key = DiskResponseCache.build_key(
            provider=self.provider_name,
            model=self.model_name,
            messages=messages,
            schema_name=response_model.__name__,
            temperature=temperature,
        )
        cached = self.cache.get(cache_key)
        if cached is not None:
            cached.parsed = response_model.model_validate(cached.parsed)
            logger.info(
                "llm_structured_call",
                provider=self.provider_name,
                model=self.model_name,
                schema=response_model.__name__,
                cached=True,
            )
            return cached

        budget = get_active_budget()
        if budget is not None:
            budget.consume(provider=self.provider_name)

        response = await self._execute_with_retry(
            lambda: self.inner.complete_structured(
                messages,
                response_model,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        )
        if budget is not None:
            budget.record_usage(response.usage.prompt_tokens, response.usage.completion_tokens)
        self.cache.set(cache_key, response)
        logger.info(
            "llm_structured_call",
            provider=self.provider_name,
            model=self.model_name,
            schema=response_model.__name__,
            cached=False,
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
        )
        return response

    async def _execute_with_retry(self, fn: Any) -> LLMResponse:
        attempt = 0
        while True:
            await self.limiter.acquire()
            try:
                return await fn()
            except (LLMQuotaExceeded, LLMProviderError) as exc:
                if isinstance(exc, LLMProviderError) and not exc.retryable:
                    raise
                if attempt >= self.max_retries:
                    raise
                retry_after = getattr(exc, "retry_after_seconds", None)
                delay = (
                    retry_after
                    if retry_after is not None and retry_after > 0
                    else self.base_backoff_seconds * (2**attempt)
                )
                logger.warning(
                    "llm_transient_retrying",
                    provider=self.provider_name,
                    attempt=attempt + 1,
                    delay_seconds=round(delay, 2),
                )
                await asyncio.sleep(min(delay, 30.0))
                attempt += 1

    async def close(self) -> None:
        await self.inner.close()
