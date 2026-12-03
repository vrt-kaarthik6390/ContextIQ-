"""Provider-agnostic LLMClient and EmbeddingClient interfaces and normalized schemas."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, Field

TModel = TypeVar("TModel", bound=BaseModel)


class LLMMessage(BaseModel):
    """Normalized chat message across all LLM providers."""

    role: Literal["system", "user", "assistant"]
    content: str


class TokenUsage(BaseModel):
    """Normalized token accounting returned by every LLM call."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ToolDefinition(BaseModel):
    """Tool specification placeholder for Phase 7+ LangGraph tool-calling."""

    name: str
    description: str
    parameters: dict[str, Any] = Field(default_factory=dict)


class LLMResponse(BaseModel):
    """Normalized response returned by complete() and complete_structured()."""

    text: str
    parsed: Any | None = None
    usage: TokenUsage = Field(default_factory=TokenUsage)
    model: str
    provider: str
    cached: bool = False
    raw: dict[str, Any] = Field(default_factory=dict)


class LLMClient(ABC):
    """Abstract provider-agnostic LLM client interface."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Return provider identifier (e.g. 'gemini', 'openai_compatible', 'fake')."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Return configured model identifier."""

    @abstractmethod
    async def complete(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.1,
        max_tokens: int = 1024,
        tools: list[ToolDefinition] | None = None,
    ) -> LLMResponse:
        """Run a text/chat completion call."""

    @abstractmethod
    async def complete_structured(
        self,
        messages: list[LLMMessage],
        response_model: type[TModel],
        *,
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        """Run a chat completion returning `response.parsed` validated as `response_model`."""

    async def close(self) -> None:
        """Release underlying HTTP/SDK sessions."""
        return None


class EmbeddingClient(ABC):
    """Abstract provider-agnostic embedding interface."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Return embedding provider identifier ('local', 'gemini', 'fake')."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Return configured embedding model identifier."""

    @property
    @abstractmethod
    def dimensions(self) -> int:
        """Return vector dimensionality."""

    @abstractmethod
    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Generate embedding vectors for a batch of document texts."""

    async def embed_query(self, query: str) -> list[float]:
        """Generate a single query vector (allows asymmetric query prefixes when needed)."""
        vectors = await self.embed_texts([query])
        return vectors[0] if vectors else []

    async def close(self) -> None:
        """Release embedding client resources."""
        return None
