"""Plain vector-only baseline retriever for Phase 11 evaluation comparisons."""

from __future__ import annotations

import time

from app.llm.base import EmbeddingClient
from app.rag.schemas import DocumentEvidenceItem, EvidenceProvenance, RetrievedContext
from app.rag.vectorstore import VectorStore


class VectorOnlyBaselineRetriever:
    """Vector-only baseline (same chunks, same embeddings, zero graph or governance metadata)."""

    def __init__(
        self,
        *,
        embedding_client: EmbeddingClient,
        vector_store: VectorStore,
    ) -> None:
        self.embedding_client = embedding_client
        self.vector_store = vector_store

    async def retrieve(self, query: str, *, top_k: int = 6) -> RetrievedContext:
        """Query vector store directly with no graph expansion or authority reranking."""
        started = time.perf_counter()
        vec = await self.embedding_client.embed_query(query)
        hits = await self.vector_store.query(vec, top_k=top_k)

        doc_evidence: list[DocumentEvidenceItem] = []
        scores: dict[str, float] = {}
        for hit in hits:
            raw_page = hit.metadata.get("page")
            page_num = int(raw_page) if isinstance(raw_page, int) and raw_page > 0 else None
            score = round(hit.score, 6)
            scores[f"doc:{hit.id}"] = score
            doc_evidence.append(
                DocumentEvidenceItem(
                    source_id=hit.id,
                    document_id=str(hit.metadata.get("document_id") or ""),
                    title=str(hit.metadata.get("title") or "Document"),
                    section_path=str(hit.metadata.get("section_path") or ""),
                    page=page_num,
                    chunk_index=int(hit.metadata.get("chunk_index", 0)),
                    content=hit.text,
                    authority_level="provisional",
                    score=score,
                    provenance=EvidenceProvenance(
                        provider="chromadb",
                        retrieval_path="native",
                        source_path=str(hit.metadata.get("source_path") or "") or None,
                        details={"mode": "vector_only_baseline"},
                    ),
                )
            )

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return RetrievedContext(
            query=query,
            mode="vector_only",
            graph_evidence=[],
            document_evidence=doc_evidence,
            scores=scores,
            warnings=[],
            elapsed_ms=elapsed_ms,
        )
