"""Pydantic v2 schemas for document ingestion, chunks, and hybrid retrieval."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class DocumentChunkResponse(BaseModel):
    """Serialized chunk metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    chunk_index: int
    section_path: str
    page: int | None
    content_hash: str
    embedding_model: str
    ingested_at: datetime


class DocumentResponse(BaseModel):
    """Serialized ingested document metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    entity_id: UUID | None
    title: str
    source_path: str
    mime_type: str
    file_hash: str
    status: str
    metadata_json: dict[str, Any]
    chunk_count: int
    ingested_at: datetime
    created_at: datetime
    updated_at: datetime


class DocumentIngestResult(BaseModel):
    """Outcome summary when uploading or reindexing documents."""

    document: DocumentResponse
    skipped_unchanged: bool = False
    chunks_created: int = 0
    cache_hits: int = 0
    embeddings_computed: int = 0
    linked_entities: list[str] = Field(default_factory=list)


class ReindexResponse(BaseModel):
    """Batch reindex summary across stored documents."""

    documents_processed: int
    total_chunks: int
    cache_hits: int
    embeddings_computed: int


class RetrieveRequest(BaseModel):
    """Request payload for POST /api/v1/retrieve."""

    query: str = Field(..., min_length=1)
    top_k: int = Field(default=6, ge=1, le=30)
    mode: Literal["hybrid", "vector_only"] = "hybrid"


class EvidenceProvenance(BaseModel):
    """Attributed source provenance attached to every retrieved evidence item."""

    provider: str
    retrieval_path: str = "native"
    source_path: str | None = None
    ingested_or_synced_at: datetime | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class GraphEvidenceItem(BaseModel):
    """Structured graph/governance evidence resolved during hybrid retrieval."""

    source_type: Literal["metric", "glossary_term", "dataset", "policy", "owner", "column"]
    source_id: str
    title: str
    section_path: str
    content: str
    authority_level: Literal["authoritative", "provisional", "unreliable"]
    governance_status: str | None = None
    score: float
    provenance: EvidenceProvenance
    related: list[str] = Field(default_factory=list)


class DocumentEvidenceItem(BaseModel):
    """Document chunk evidence with section attribution and hybrid score."""

    source_type: Literal["document_chunk"] = "document_chunk"
    source_id: str
    document_id: str
    title: str
    section_path: str
    page: int | None = None
    chunk_index: int
    content: str
    authority_level: Literal["authoritative", "provisional", "unreliable"]
    score: float
    provenance: EvidenceProvenance
    matched_entities: list[str] = Field(default_factory=list)


class RetrievedContext(BaseModel):
    """Unified attributed retrieval output returned by HybridRetriever and Baseline."""

    query: str
    mode: Literal["hybrid", "vector_only"]
    graph_evidence: list[GraphEvidenceItem] = Field(default_factory=list)
    document_evidence: list[DocumentEvidenceItem] = Field(default_factory=list)
    scores: dict[str, float] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    elapsed_ms: float = 0.0
