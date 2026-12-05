"""Google Gemini API client using the official google-genai SDK."""

from __future__ import annotations

import json
import re
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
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

_RETRY_AFTER_RE = re.compile(r"retry(?:\s+in|\s+after)?[:=\s]+([0-9]+(?:\.[0-9]+)?)s?", re.I)


def _extract_retry_after(exc: Exception) -> float | None:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None)
    if headers and "retry-after" in headers:
        try:
            return float(headers["retry-after"])
        except (TypeError, ValueError):
            pass
    m = _RETRY_AFTER_RE.search(str(exc))
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def _is_quota_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 429:
        return True
    msg = str(exc).upper()
    return "429" in msg or "RESOURCE_EXHAUSTED" in msg or "QUOTA" in msg


def _is_transient_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (500, 502, 503, 504):
        return True
    msg = str(exc).upper()
    return "503 UNAVAILABLE" in msg or "UNAVAILABLE" in msg


def _to_genai_contents(
    messages: list[LLMMessage],
) -> tuple[str | None, list[genai_types.Content]]:
    system_parts: list[str] = []
    contents: list[genai_types.Content] = []
    for msg in messages:
        if msg.role == "system":
            system_parts.append(msg.content)
        else:
            role = "model" if msg.role == "assistant" else "user"
            contents.append(
                genai_types.Content(
                    role=role,
                    parts=[genai_types.Part.from_text(text=msg.content)],
                )
            )
    if not contents:
        contents.append(
            genai_types.Content(
                role="user",
                parts=[genai_types.Part.from_text(text="\n".join(system_parts) or "Hello")],
            )
        )
    system_instruction = "\n\n".join(system_parts) if system_parts else None
    return system_instruction, contents


def _extract_usage(response: Any) -> TokenUsage:
    meta = getattr(response, "usage_metadata", None)
    if meta is None:
        return TokenUsage()
    prompt_t = int(getattr(meta, "prompt_token_count", 0) or 0)
    comp_t = int(getattr(meta, "candidates_token_count", 0) or 0)
    total_t = int(getattr(meta, "total_token_count", prompt_t + comp_t) or (prompt_t + comp_t))
    return TokenUsage(
        prompt_tokens=prompt_t,
        completion_tokens=comp_t,
        total_tokens=total_t,
    )


class GeminiLLMClient(LLMClient):
    """Default LLM client backed by Google Gemini API (`google-genai`)."""

    def __init__(self, *, api_key: str, model: str) -> None:
        if not api_key:
            raise LLMProviderError("GEMINI_API_KEY is required when LLM_PROVIDER='gemini'.")
        if not model:
            raise LLMProviderError("LLM_MODEL must be configured for GeminiLLMClient.")
        self._model = model
        self._client = genai.Client(api_key=api_key)

    @property
    def provider_name(self) -> str:
        return "gemini"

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
        """Execute a Gemini text completion call."""
        system_instruction, contents = _to_genai_contents(messages)
        cfg = genai_types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=temperature,
            max_output_tokens=max(max_tokens, 2048),
        )
        try:
            resp = await self._client.aio.models.generate_content(
                model=self._model,
                contents=contents,
                config=cfg,
            )
        except genai_errors.APIError as exc:
            if _is_quota_error(exc):
                raise LLMQuotaExceeded(
                    f"Gemini quota/rate limit exceeded: {exc}",
                    provider="gemini",
                    retry_after_seconds=_extract_retry_after(exc),
                ) from exc
            raise LLMProviderError(
                f"Gemini API error: {exc}", retryable=_is_transient_error(exc)
            ) from exc
        except Exception as exc:
            if _is_quota_error(exc):
                raise LLMQuotaExceeded(
                    f"Gemini quota/rate limit exceeded: {exc}",
                    provider="gemini",
                    retry_after_seconds=_extract_retry_after(exc),
                ) from exc
            raise LLMProviderError(f"Gemini client error: {exc}") from exc

        text = getattr(resp, "text", None) or ""
        return LLMResponse(
            text=text,
            usage=_extract_usage(resp),
            model=self._model,
            provider="gemini",
        )

    async def complete_structured(
        self,
        messages: list[LLMMessage],
        response_model: type[TModel],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        """Use native Gemini structured JSON schema output with 1 Pydantic repair retry."""
        system_instruction, contents = _to_genai_contents(messages)
        cfg = genai_types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=response_model,
            temperature=temperature,
            max_output_tokens=max_tokens,
        )

        async def _call(call_contents: list[genai_types.Content]) -> Any:
            try:
                return await self._client.aio.models.generate_content(
                    model=self._model,
                    contents=call_contents,
                    config=cfg,
                )
            except genai_errors.APIError as exc:
                if _is_quota_error(exc):
                    raise LLMQuotaExceeded(
                        f"Gemini quota/rate limit exceeded: {exc}",
                        provider="gemini",
                        retry_after_seconds=_extract_retry_after(exc),
                    ) from exc
                raise LLMProviderError(
                    f"Gemini structured error: {exc}", retryable=_is_transient_error(exc)
                ) from exc

        resp = await _call(contents)
        text = getattr(resp, "text", None) or "{}"
        usage = _extract_usage(resp)
        try:
            parsed = response_model.model_validate_json(text)
            return LLMResponse(
                text=text,
                parsed=parsed,
                usage=usage,
                model=self._model,
                provider="gemini",
            )
        except ValidationError as first_err:
            # One deterministic repair retry asking Gemini to fix validation failure
            repair_prompt = (
                f"Previous JSON failed schema validation: {first_err}. "
                f"Return valid JSON strictly matching schema: "
                f"{json.dumps(response_model.model_json_schema())}. "
                f"Broken JSON: {text}"
            )
            repair_contents = [
                *contents,
                genai_types.Content(
                    role="user",
                    parts=[genai_types.Part.from_text(text=repair_prompt)],
                ),
            ]
            resp2 = await _call(repair_contents)
            text2 = getattr(resp2, "text", None) or "{}"
            usage2 = _extract_usage(resp2)
            total_usage = TokenUsage(
                prompt_tokens=usage.prompt_tokens + usage2.prompt_tokens,
                completion_tokens=usage.completion_tokens + usage2.completion_tokens,
                total_tokens=usage.total_tokens + usage2.total_tokens,
            )
            try:
                parsed2 = response_model.model_validate_json(text2)
            except ValidationError as second_err:
                raise LLMStructuredOutputError(
                    f"Gemini structured output invalid after repair retry: {second_err}"
                ) from second_err
            return LLMResponse(
                text=text2,
                parsed=parsed2,
                usage=total_usage,
                model=self._model,
                provider="gemini",
            )
