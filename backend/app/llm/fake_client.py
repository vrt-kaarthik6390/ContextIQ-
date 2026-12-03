"""Deterministic fake LLM & hash-based embedding clients for fast offline tests."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Literal, get_args, get_origin

from app.llm.base import (
    EmbeddingClient,
    LLMClient,
    LLMMessage,
    LLMResponse,
    TModel,
    TokenUsage,
    ToolDefinition,
)

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


class FakeLLMClient(LLMClient):
    """Deterministic fake LLM generating predictable responses and valid Pydantic schemas."""

    def __init__(self, model_name: str = "fake-llm-v1") -> None:
        self._model_name = model_name
        self.calls: list[list[LLMMessage]] = []

    @property
    def provider_name(self) -> str:
        return "fake"

    @property
    def model_name(self) -> str:
        return self._model_name

    async def complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1024,
        tools: list[ToolDefinition] | None = None,
    ) -> LLMResponse:
        """Return deterministic echo summary with simulated token usage."""
        self.calls.append(messages)
        prompt_text = " ".join(m.content for m in messages)
        prompt_tokens = max(1, len(prompt_text.split()))
        reply = f"Fake response for: {messages[-1].content[:120]}" if messages else "Fake response"
        comp_tokens = max(1, len(reply.split()))
        return LLMResponse(
            text=reply,
            usage=TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=comp_tokens,
                total_tokens=prompt_tokens + comp_tokens,
            ),
            model=self._model_name,
            provider="fake",
        )

    async def complete_structured(
        self,
        messages: list[LLMMessage],
        response_model: type[TModel],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        """Construct a deterministic valid instance of `response_model` from its fields."""
        self.calls.append(messages)
        sample_data: dict[str, Any] = {}
        for fname, finfo in response_model.model_fields.items():
            if not finfo.is_required():
                continue
            ann = finfo.annotation
            if ann is int:
                sample_data[fname] = 1
            elif ann is float:
                sample_data[fname] = 0.9
            elif ann is bool:
                sample_data[fname] = True
            elif ann is list or getattr(ann, "__origin__", None) is list:
                sample_data[fname] = []
            elif ann is dict or getattr(ann, "__origin__", None) is dict:
                sample_data[fname] = {}
            elif get_origin(ann) is Literal and get_args(ann):
                sample_data[fname] = get_args(ann)[0]
            else:
                sample_data[fname] = f"fake_{fname}"

        parsed = response_model.model_validate(sample_data)
        text = parsed.model_dump_json()
        return LLMResponse(
            text=text,
            parsed=parsed,
            usage=TokenUsage(prompt_tokens=16, completion_tokens=12, total_tokens=28),
            model=self._model_name,
            provider="fake",
        )


class FakeEmbeddingClient(EmbeddingClient):
    """Deterministic feature-hashed embedding client with zero external dependencies.

    Projects word unigrams, bigrams, and character 3-grams onto a normalized L2 vector so
    overlapping domain terms (e.g. 'active user', 'revenue', 'pii') rank reliably in ChromaDB.
    """

    def __init__(self, dimensions: int = 384, model_name: str = "fake-hash-384") -> None:
        self._dimensions = dimensions
        self._model_name = model_name

    @property
    def provider_name(self) -> str:
        return "fake"

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def _hash_embed(self, text: str) -> list[float]:
        vec = [0.0] * self._dimensions
        tokens = _TOKEN_RE.findall(text.lower())
        features: list[tuple[str, float]] = [(t, 2.0) for t in tokens]
        for i in range(len(tokens) - 1):
            features.append((f"{tokens[i]}_{tokens[i + 1]}", 3.0))
        cleaned = " ".join(tokens)
        for i in range(max(0, len(cleaned) - 2)):
            features.append((f"tri:{cleaned[i : i + 3]}", 0.5))

        if not features:
            features = [("__empty__", 1.0)]

        for feat, weight in features:
            digest = hashlib.sha256(feat.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % self._dimensions
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign * weight

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Deterministically embed texts without model downloads or network calls."""
        return [self._hash_embed(t) for t in texts]
