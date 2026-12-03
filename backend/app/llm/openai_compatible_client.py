"""Generic OpenAI-compatible client (OpenAI, xAI Grok, Groq, OpenRouter, Ollama)."""

from __future__ import annotations

import json
from typing import Any

from openai import APIStatusError, AsyncOpenAI, RateLimitError
from pydantic import ValidationError

from app.llm.base import (
    LLMClient,
    LLMMessage,
    LLMResponse,
    TModel,
    TokenUsage,
    ToolDefinition,
)
from app.llm.exceptions import (
    LLMProviderError,
    LLMQuotaExceeded,
    LLMStructuredOutputError,
)


class OpenAICompatibleLLMClient(LLMClient):
    """Provider-agnostic OpenAI chat-completions client driven solely by config."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str | None = None,
    ) -> None:
        if not model:
            raise LLMProviderError("LLM_MODEL must be configured for OpenAICompatibleLLMClient.")
        self._model = model
        self._base_url = base_url or None
        self._client = AsyncOpenAI(
            api_key=api_key or "ollama",
            base_url=self._base_url,
        )

    @property
    def provider_name(self) -> str:
        return "openai_compatible"

    @property
    def model_name(self) -> str:
        return self._model

    async def complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1024,
        tools: list[ToolDefinition] | None = None,
    ) -> LLMResponse:
        """Execute chat completion via AsyncOpenAI."""
        payload_msgs: list[dict[str, str]] = [
            {"role": m.role, "content": m.content} for m in messages
        ]
        try:
            resp = await self._client.chat.completions.create(
                model=self._model,
                messages=payload_msgs,  # type: ignore[arg-type]
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except RateLimitError as exc:
            retry_after = self._extract_retry_after(exc)
            raise LLMQuotaExceeded(
                f"OpenAI-compatible rate limit exceeded: {exc}",
                provider="openai_compatible",
                retry_after_seconds=retry_after,
            ) from exc
        except APIStatusError as exc:
            if exc.status_code == 429:
                raise LLMQuotaExceeded(
                    f"Rate limit exceeded: {exc}",
                    provider="openai_compatible",
                    retry_after_seconds=self._extract_retry_after(exc),
                ) from exc
            raise LLMProviderError(f"OpenAI-compatible API error: {exc}") from exc

        text = resp.choices[0].message.content or ""
        usage = self._extract_usage(resp)
        return LLMResponse(
            text=text,
            usage=usage,
            model=self._model,
            provider="openai_compatible",
        )

    async def complete_structured(
        self,
        messages: list[LLMMessage],
        response_model: type[TModel],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        """Instruct JSON schema output, validate via Pydantic, with one repair retry."""
        schema_json = json.dumps(response_model.model_json_schema())
        augmented: list[dict[str, str]] = [
            {
                "role": "system",
                "content": (
                    "Respond strictly with valid JSON conforming to this Pydantic schema: "
                    f"{schema_json}"
                ),
            },
            *[{"role": m.role, "content": m.content} for m in messages],
        ]

        async def _call(msgs: list[dict[str, str]]) -> Any:
            try:
                return await self._client.chat.completions.create(
                    model=self._model,
                    messages=msgs,  # type: ignore[arg-type]
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format={"type": "json_object"},
                )
            except RateLimitError as exc:
                raise LLMQuotaExceeded(
                    f"Rate limit exceeded: {exc}",
                    provider="openai_compatible",
                    retry_after_seconds=self._extract_retry_after(exc),
                ) from exc
            except APIStatusError as exc:
                if exc.status_code == 429:
                    raise LLMQuotaExceeded(
                        f"Rate limit exceeded: {exc}",
                        provider="openai_compatible",
                        retry_after_seconds=self._extract_retry_after(exc),
                    ) from exc
                raise LLMProviderError(f"OpenAI-compatible API error: {exc}") from exc

        resp = await _call(augmented)
        text = resp.choices[0].message.content or "{}"
        usage = self._extract_usage(resp)
        try:
            parsed = response_model.model_validate_json(text)
            return LLMResponse(
                text=text,
                parsed=parsed,
                usage=usage,
                model=self._model,
                provider="openai_compatible",
            )
        except ValidationError as first_err:
            repair_msgs = [
                *augmented,
                {"role": "assistant", "content": text},
                {
                    "role": "user",
                    "content": (
                        f"Your JSON failed validation: {first_err}. Return fixed valid JSON only."
                    ),
                },
            ]
            resp2 = await _call(repair_msgs)
            text2 = resp2.choices[0].message.content or "{}"
            usage2 = self._extract_usage(resp2)
            total_usage = TokenUsage(
                prompt_tokens=usage.prompt_tokens + usage2.prompt_tokens,
                completion_tokens=usage.completion_tokens + usage2.completion_tokens,
                total_tokens=usage.total_tokens + usage2.total_tokens,
            )
            try:
                parsed2 = response_model.model_validate_json(text2)
            except ValidationError as second_err:
                raise LLMStructuredOutputError(
                    f"OpenAI-compatible structured output invalid after retry: {second_err}"
                ) from second_err
            return LLMResponse(
                text=text2,
                parsed=parsed2,
                usage=total_usage,
                model=self._model,
                provider="openai_compatible",
            )

    @staticmethod
    def _extract_usage(resp: Any) -> TokenUsage:
        u = getattr(resp, "usage", None)
        if u is None:
            return TokenUsage()
        return TokenUsage(
            prompt_tokens=int(getattr(u, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(u, "completion_tokens", 0) or 0),
            total_tokens=int(getattr(u, "total_tokens", 0) or 0),
        )

    @staticmethod
    def _extract_retry_after(exc: Exception) -> float | None:
        resp = getattr(exc, "response", None)
        headers = getattr(resp, "headers", None)
        if headers and "retry-after" in headers:
            try:
                return float(headers["retry-after"])
            except (TypeError, ValueError):
                return None
        return None

    async def close(self) -> None:
        await self._client.close()
