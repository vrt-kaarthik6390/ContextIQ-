"""Optional Google Gemini embedding client (off by default)."""

from __future__ import annotations

from google import genai
from google.genai import errors as genai_errors

from app.llm.base import EmbeddingClient
from app.llm.exceptions import LLMProviderError, LLMQuotaExceeded


class GeminiEmbeddingClient(EmbeddingClient):
    """Optional Gemini embedding provider behind the common EmbeddingClient interface."""

    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "gemini-embedding-001",
        dimensions: int = 768,
    ) -> None:
        if not api_key:
            raise LLMProviderError("GEMINI_API_KEY is required for GeminiEmbeddingClient.")
        self._client = genai.Client(api_key=api_key)
        self._model_name = model_name
        self._dimensions = dimensions

    @property
    def provider_name(self) -> str:
        return "gemini"

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Embed texts batch via google-genai async embed_content."""
        if not texts:
            return []
        vectors: list[list[float]] = []
        for text in texts:
            try:
                res = await self._client.aio.models.embed_content(
                    model=self._model_name,
                    contents=text,
                )
            except genai_errors.APIError as exc:
                if getattr(exc, "code", None) == 429 or "429" in str(exc):
                    raise LLMQuotaExceeded(
                        f"Gemini embedding quota exceeded: {exc}",
                        provider="gemini",
                    ) from exc
                raise LLMProviderError(f"Gemini embedding error: {exc}") from exc
            embs = getattr(res, "embeddings", None) or []
            if embs and getattr(embs[0], "values", None):
                vals = [float(v) for v in embs[0].values]
                self._dimensions = len(vals)
                vectors.append(vals)
            else:
                vectors.append([0.0] * self._dimensions)
        return vectors
