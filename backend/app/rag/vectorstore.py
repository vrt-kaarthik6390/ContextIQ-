"""Vector store abstraction plus ChromaDB HTTP client and in-memory implementations."""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import chromadb


@dataclass(slots=True)
class VectorDocument:
    """Chunk + vector payload ready to be stored in a vector store."""

    id: str
    text: str
    embedding: list[float]
    metadata: dict[str, str | int | float | bool] = field(default_factory=dict)


@dataclass(slots=True)
class VectorSearchHit:
    """Single vector similarity search result."""

    id: str
    text: str
    metadata: dict[str, Any]
    distance: float
    score: float


class VectorStore(ABC):
    """Thin abstract vector store interface so ChromaDB stays swappable."""

    @abstractmethod
    async def heartbeat(self) -> bool:
        """Check vector store connectivity."""

    @abstractmethod
    async def upsert(self, items: list[VectorDocument]) -> int:
        """Insert or update chunk vectors idempotently by ID."""

    @abstractmethod
    async def query(
        self,
        embedding: list[float],
        *,
        top_k: int = 8,
        where: dict[str, Any] | None = None,
    ) -> list[VectorSearchHit]:
        """Return top-k nearest vectors sorted by descending similarity score."""

    @abstractmethod
    async def delete_by_document_id(self, document_id: str) -> None:
        """Remove all vectors belonging to `document_id`."""

    @abstractmethod
    async def count(self) -> int:
        """Return total stored chunks."""


class ChromaVectorStore(VectorStore):
    """ChromaDB AsyncHttpClient implementation."""

    def __init__(
        self,
        *,
        host: str = "chromadb",
        port: int = 8000,
        collection_name: str = "contextiq_documents",
    ) -> None:
        self.host = host
        self.port = port
        self.collection_name = collection_name
        self._client: Any | None = None
        self._collection: Any | None = None

    async def _get_client(self) -> Any:
        if self._client is None:
            self._client = await chromadb.AsyncHttpClient(host=self.host, port=self.port)
        return self._client

    async def _get_collection(self) -> Any:
        if self._collection is None:
            client = await self._get_client()
            self._collection = await client.get_or_create_collection(
                name=self.collection_name,
                metadata={"hnsw:space": "cosine"},
            )
        return self._collection

    async def heartbeat(self) -> bool:
        client = await self._get_client()
        hb = await client.heartbeat()
        return isinstance(hb, int) and hb > 0

    async def upsert(self, items: list[VectorDocument]) -> int:
        if not items:
            return 0
        collection = await self._get_collection()
        await collection.upsert(
            ids=[item.id for item in items],
            documents=[item.text for item in items],
            embeddings=[item.embedding for item in items],
            metadatas=[item.metadata for item in items],
        )
        return len(items)

    async def query(
        self,
        embedding: list[float],
        *,
        top_k: int = 8,
        where: dict[str, Any] | None = None,
    ) -> list[VectorSearchHit]:
        collection = await self._get_collection()
        existing_count = await collection.count()
        if existing_count == 0:
            return []
        kwargs: dict[str, Any] = {
            "query_embeddings": [embedding],
            "n_results": min(max(1, top_k), existing_count),
            "include": ["documents", "metadatas", "distances"],
        }
        if where:
            kwargs["where"] = where
        res = await collection.query(**kwargs)

        ids_list = (res.get("ids") or [[]])[0]
        docs_list = (res.get("documents") or [[]])[0]
        metas_list = (res.get("metadatas") or [[]])[0]
        dists_list = (res.get("distances") or [[]])[0]

        hits: list[VectorSearchHit] = []
        for idx, cid in enumerate(ids_list):
            dist = float(dists_list[idx]) if idx < len(dists_list) else 1.0
            score = max(0.0, 1.0 - dist)
            hits.append(
                VectorSearchHit(
                    id=str(cid),
                    text=str(docs_list[idx]) if idx < len(docs_list) else "",
                    metadata=dict(metas_list[idx] or {}) if idx < len(metas_list) else {},
                    distance=dist,
                    score=score,
                )
            )
        return hits

    async def delete_by_document_id(self, document_id: str) -> None:
        collection = await self._get_collection()
        await collection.delete(where={"document_id": document_id})

    async def count(self) -> int:
        collection = await self._get_collection()
        return int(await collection.count())


class InMemoryVectorStore(VectorStore):
    """Lightweight cosine-similarity VectorStore for pure unit tests."""

    def __init__(self) -> None:
        self._store: dict[str, VectorDocument] = {}

    async def heartbeat(self) -> bool:
        return True

    async def upsert(self, items: list[VectorDocument]) -> int:
        for item in items:
            self._store[item.id] = item
        return len(items)

    async def query(
        self,
        embedding: list[float],
        *,
        top_k: int = 8,
        where: dict[str, Any] | None = None,
    ) -> list[VectorSearchHit]:
        scored: list[VectorSearchHit] = []
        for item in self._store.values():
            if where and any(item.metadata.get(k) != v for k, v in where.items()):
                continue
            sim = _cosine_sim(embedding, item.embedding)
            dist = max(0.0, 1.0 - sim)
            scored.append(
                VectorSearchHit(
                    id=item.id,
                    text=item.text,
                    metadata=dict(item.metadata),
                    distance=dist,
                    score=sim,
                )
            )
        scored.sort(key=lambda h: h.score, reverse=True)
        return scored[:top_k]

    async def delete_by_document_id(self, document_id: str) -> None:
        to_del = [
            cid
            for cid, doc in self._store.items()
            if doc.metadata.get("document_id") == document_id
        ]
        for cid in to_del:
            del self._store[cid]

    async def count(self) -> int:
        return len(self._store)


def _cosine_sim(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)
