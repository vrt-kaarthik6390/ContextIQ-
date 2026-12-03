"""Local CPU sentence-transformers embedding client (default, free, offline)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from app.llm.base import EmbeddingClient

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

_BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class LocalSentenceTransformerEmbeddingClient(EmbeddingClient):
    """Default offline CPU embedding client backed by sentence-transformers."""

    def __init__(
        self,
        *,
        model_name: str = "BAAI/bge-small-en-v1.5",
        batch_size: int = 32,
        dimensions: int = 384,
    ) -> None:
        self._model_name = model_name
        self._batch_size = max(1, batch_size)
        self._dimensions = dimensions
        self._model: SentenceTransformer | None = None

    @property
    def provider_name(self) -> str:
        return "local"

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def _get_model(self) -> SentenceTransformer:
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self._model_name, device="cpu")
            dim_fn = getattr(self._model, "get_embedding_dimension", None) or getattr(
                self._model, "get_sentence_embedding_dimension", None
            )
            dim = dim_fn() if dim_fn is not None else None
            if isinstance(dim, int) and dim > 0:
                self._dimensions = dim
        return self._model

    def _encode_sync(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._get_model()
        encoded: Any = model.encode(
            texts,
            batch_size=self._batch_size,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        return [vec.tolist() if hasattr(vec, "tolist") else list(vec) for vec in encoded]

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Encode a batch of document texts on CPU in a worker thread."""
        return await asyncio.to_thread(self._encode_sync, texts)

    async def embed_query(self, query: str) -> list[float]:
        """Encode a search query with BGE retrieval prompt prefix when applicable."""
        formatted = f"{_BGE_QUERY_PREFIX}{query}" if "bge" in self._model_name.lower() else query
        vecs = await self.embed_texts([formatted])
        return vecs[0] if vecs else []
