"""Document ingestion service with content-hash caching, batch embedding, and ChromaDB."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph.models import CGEntity
from app.llm.base import EmbeddingClient
from app.rag.ingestion.chunker import ChunkDraft, chunk_sections
from app.rag.ingestion.entity_linker import link_document_to_graph
from app.rag.ingestion.loaders import infer_mime_type, load_document_sections
from app.rag.models import RagDocument, RagDocumentChunk, RagEmbeddingCache
from app.rag.schemas import (
    DocumentIngestResult,
    DocumentResponse,
    ReindexResponse,
)
from app.rag.vectorstore import VectorDocument, VectorStore


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class DocumentIngestionService:
    """Ingests enterprise documents idempotently into PostgreSQL, ChromaDB, and CECG."""

    def __init__(
        self,
        embedding_client: EmbeddingClient,
        vector_store: VectorStore,
        *,
        batch_size: int = 32,
    ) -> None:
        self.embedding_client = embedding_client
        self.vector_store = vector_store
        self.batch_size = max(1, batch_size)

    async def ingest_bytes(
        self,
        session: AsyncSession,
        *,
        source_path: str,
        raw_bytes: bytes,
        extra_metadata: dict[str, Any] | None = None,
        force: bool = False,
    ) -> DocumentIngestResult:
        """Load, chunk, cache-aware embed, upsert to ChromaDB, and link in CECG."""
        file_hash = _sha256_bytes(raw_bytes)
        existing = await session.scalar(
            select(RagDocument).where(RagDocument.source_path == source_path)
        )
        if existing is not None and existing.file_hash == file_hash and not force:
            return DocumentIngestResult(
                document=DocumentResponse.model_validate(existing),
                skipped_unchanged=True,
                chunks_created=existing.chunk_count,
                cache_hits=0,
                embeddings_computed=0,
            )

        mime_type = infer_mime_type(source_path)
        doc_title, sections = load_document_sections(source_path, raw_bytes)
        chunks = chunk_sections(sections)
        full_text = "\n\n".join(s.text for s in sections)
        lowered = full_text.lower()
        is_outdated = bool(
            (extra_metadata or {}).get("outdated")
            or "outdated" in source_path.lower()
            or "deprecated legacy" in lowered
            or "status: outdated" in lowered
        )
        doc_meta = {
            **(extra_metadata or {}),
            "outdated": is_outdated,
        }
        now = datetime.now(UTC)

        if existing is None:
            doc = RagDocument(
                title=doc_title,
                source_path=source_path,
                mime_type=mime_type,
                file_hash=file_hash,
                status="stale" if is_outdated else "active",
                metadata_json=doc_meta,
                chunk_count=len(chunks),
                ingested_at=now,
            )
            session.add(doc)
            await session.flush()
        else:
            doc = existing
            doc.title = doc_title
            doc.mime_type = mime_type
            doc.file_hash = file_hash
            doc.status = "stale" if is_outdated else "active"
            doc.metadata_json = {**doc.metadata_json, **doc_meta}
            doc.chunk_count = len(chunks)
            doc.ingested_at = now
            await session.execute(
                delete(RagDocumentChunk).where(RagDocumentChunk.document_id == doc.id)
            )
            await self.vector_store.delete_by_document_id(str(doc.id))
            await session.flush()

        vectors, cache_hits, computed = await self._embed_with_cache(session, chunks)

        vector_docs: list[VectorDocument] = []
        for chunk, vec in zip(chunks, vectors, strict=True):
            chunk_row = RagDocumentChunk(
                document_id=doc.id,
                chunk_index=chunk.chunk_index,
                section_path=chunk.section_path[:512],
                page=chunk.page,
                content=chunk.content,
                content_hash=chunk.content_hash,
                embedding_model=self.embedding_client.model_name,
                metadata_json={
                    "title": chunk.title,
                    "source_path": source_path,
                    "outdated": is_outdated,
                },
                ingested_at=now,
            )
            session.add(chunk_row)
            vector_docs.append(
                VectorDocument(
                    id=f"{doc.id}:{chunk.chunk_index}",
                    text=chunk.content,
                    embedding=vec,
                    metadata={
                        "document_id": str(doc.id),
                        "title": chunk.title,
                        "source_path": source_path,
                        "section_path": chunk.section_path,
                        "page": int(chunk.page) if chunk.page is not None else -1,
                        "chunk_index": int(chunk.chunk_index),
                        "content_hash": chunk.content_hash,
                        "ingested_at": now.isoformat(),
                        "outdated": is_outdated,
                    },
                )
            )

        await session.flush()
        await self.vector_store.upsert(vector_docs)
        linked = await link_document_to_graph(session, doc, full_text)
        await session.commit()
        await session.refresh(doc)

        return DocumentIngestResult(
            document=DocumentResponse.model_validate(doc),
            skipped_unchanged=False,
            chunks_created=len(chunks),
            cache_hits=cache_hits,
            embeddings_computed=computed,
            linked_entities=linked,
        )

    async def ingest_directory(
        self,
        session: AsyncSession,
        directory: str | Path,
    ) -> list[DocumentIngestResult]:
        """Ingest all supported files inside a directory deterministically."""
        root = Path(directory)
        results: list[DocumentIngestResult] = []
        for path in sorted(root.iterdir()):
            if path.is_file():
                try:
                    infer_mime_type(path.name)
                except ValueError:
                    continue
                res = await self.ingest_bytes(
                    session,
                    source_path=str(path),
                    raw_bytes=path.read_bytes(),
                )
                results.append(res)
        return results

    async def list_documents(self, session: AsyncSession) -> list[DocumentResponse]:
        """List all ingested documents ordered by title."""
        rows = (await session.scalars(select(RagDocument).order_by(RagDocument.title))).all()
        return [DocumentResponse.model_validate(r) for r in rows]

    async def delete_document(self, session: AsyncSession, doc_id: UUID) -> bool:
        """Delete document from Postgres, ChromaDB, and soft-clean CECG entity."""
        doc = await session.get(RagDocument, doc_id)
        if doc is None:
            return False
        await self.vector_store.delete_by_document_id(str(doc.id))
        if doc.entity_id is not None:
            ent = await session.get(CGEntity, doc.entity_id)
            if ent is not None:
                await session.delete(ent)
        await session.delete(doc)
        await session.commit()
        return True

    async def reindex_all(self, session: AsyncSession) -> ReindexResponse:
        """Re-embed/upsert all stored document chunks using embedding cache into VectorStore."""
        docs = list((await session.scalars(select(RagDocument))).all())
        total_chunks = 0
        total_cache_hits = 0
        total_computed = 0

        for doc in docs:
            chunks = list(
                (
                    await session.scalars(
                        select(RagDocumentChunk)
                        .where(RagDocumentChunk.document_id == doc.id)
                        .order_by(RagDocumentChunk.chunk_index)
                    )
                ).all()
            )
            drafts = [
                ChunkDraft(
                    chunk_index=c.chunk_index,
                    title=doc.title,
                    section_path=c.section_path,
                    page=c.page,
                    content=c.content,
                    content_hash=c.content_hash,
                )
                for c in chunks
            ]
            vectors, hits, computed = await self._embed_with_cache(session, drafts)
            await self.vector_store.delete_by_document_id(str(doc.id))
            vdocs = [
                VectorDocument(
                    id=f"{doc.id}:{c.chunk_index}",
                    text=c.content,
                    embedding=vec,
                    metadata={
                        "document_id": str(doc.id),
                        "title": doc.title,
                        "source_path": doc.source_path,
                        "section_path": c.section_path,
                        "page": int(c.page) if c.page is not None else -1,
                        "chunk_index": int(c.chunk_index),
                        "content_hash": c.content_hash,
                        "ingested_at": doc.ingested_at.isoformat(),
                        "outdated": bool(doc.metadata_json.get("outdated", False)),
                    },
                )
                for c, vec in zip(chunks, vectors, strict=True)
            ]
            await self.vector_store.upsert(vdocs)
            total_chunks += len(chunks)
            total_cache_hits += hits
            total_computed += computed

        await session.commit()
        return ReindexResponse(
            documents_processed=len(docs),
            total_chunks=total_chunks,
            cache_hits=total_cache_hits,
            embeddings_computed=total_computed,
        )

    async def _embed_with_cache(
        self,
        session: AsyncSession,
        chunks: list[ChunkDraft],
    ) -> tuple[list[list[float]], int, int]:
        if not chunks:
            return [], 0, 0
        model_name = self.embedding_client.model_name
        hashes = list({c.content_hash for c in chunks})
        cached_rows = list(
            (
                await session.scalars(
                    select(RagEmbeddingCache).where(
                        RagEmbeddingCache.model_name == model_name,
                        RagEmbeddingCache.content_hash.in_(hashes),
                    )
                )
            ).all()
        )
        cache_map: dict[str, list[float]] = {
            r.content_hash: list(r.vector_json) for r in cached_rows
        }

        missing_drafts: list[ChunkDraft] = []
        seen_missing: set[str] = set()
        for c in chunks:
            if c.content_hash not in cache_map and c.content_hash not in seen_missing:
                seen_missing.add(c.content_hash)
                missing_drafts.append(c)

        cache_hits = len(chunks) - len(missing_drafts)
        computed = 0
        for i in range(0, len(missing_drafts), self.batch_size):
            batch = missing_drafts[i : i + self.batch_size]
            vecs = await self.embedding_client.embed_texts([b.content for b in batch])
            for draft, vec in zip(batch, vecs, strict=True):
                cache_map[draft.content_hash] = vec
                session.add(
                    RagEmbeddingCache(
                        content_hash=draft.content_hash,
                        model_name=model_name,
                        dimensions=len(vec),
                        vector_json=vec,
                    )
                )
                computed += 1

        vectors = [cache_map[c.content_hash] for c in chunks]
        return vectors, cache_hits, computed
