"""Pydantic v2 schemas for CECG entities, relationships, provenance, lineage, and sync."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

EntityType = Literal[
    "database",
    "schema",
    "dataset",
    "column",
    "business_metric",
    "glossary_term",
    "owner",
    "dashboard",
    "transformation",
    "domain",
    "policy",
    "document",
]

RelationshipType = Literal[
    "CONTAINS",
    "STORED_IN",
    "DERIVED_FROM",
    "COMPUTED_FROM",
    "DEFINED_BY",
    "OWNED_BY",
    "USED_IN",
    "TAGGED_WITH",
    "GOVERNED_BY",
    "RELATES_TO",
    "REFERENCES",
]

EntityStatus = Literal["active", "stale", "removed"]


class ProvenanceResponse(BaseModel):
    """Serialized provenance record for an entity or relationship."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    object_kind: Literal["entity", "relationship"]
    object_id: UUID
    provider: str
    provider_asset_id: str
    retrieval_path: Literal["native", "mcp"]
    retrieved_at: datetime
    evidence: dict[str, Any]
    raw_hash: str
    raw_payload: dict[str, Any]
    created_at: datetime


class EntitySummary(BaseModel):
    """Canonical entity summary returned by search and graph queries."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    type: EntityType
    name: str
    qualified_name: str
    description: str | None
    status: EntityStatus
    attributes: dict[str, Any]
    canonical_key: str
    last_synced_at: datetime | None
    stale_after_seconds: int
    last_seen_at: datetime
    is_stale: bool
    created_at: datetime
    updated_at: datetime


class EntityDetailResponse(EntitySummary):
    """Detailed entity view including all multi-source provenance rows."""

    provenance: list[ProvenanceResponse] = Field(default_factory=list)


class EntitySearchResponse(BaseModel):
    """Paginated search result for canonical entities."""

    items: list[EntitySummary]
    total: int
    limit: int
    offset: int


class RelationshipEdgeView(BaseModel):
    """Relationship edge connecting two entity summaries with provenance summary."""

    id: UUID
    type: RelationshipType
    source_id: UUID
    target_id: UUID
    inferred: bool
    confidence: float
    attributes: dict[str, Any]
    providers: list[str] = Field(default_factory=list)
    retrieval_paths: list[str] = Field(default_factory=list)


class NeighborResponse(BaseModel):
    """Entity neighbor together with its connecting relationship edge."""

    direction: Literal["outgoing", "incoming"]
    relationship: RelationshipEdgeView
    entity: EntitySummary


class LineageStep(BaseModel):
    """Single hop within a multi-hop recursive lineage path."""

    depth: int
    relationship_id: UUID
    relationship_type: RelationshipType
    source_id: UUID
    source_qualified_name: str
    target_id: UUID
    target_qualified_name: str
    inferred: bool
    confidence: float
    providers: list[str] = Field(default_factory=list)
    retrieval_paths: list[str] = Field(default_factory=list)


class LineagePath(BaseModel):
    """Ordered lineage path from root entity to a reached ancestor/descendant."""

    target_entity: EntitySummary
    depth: int
    steps: list[LineageStep]


class ContextLineageResponse(BaseModel):
    """Recursive multi-hop lineage traversal output."""

    root: EntitySummary
    direction: Literal["upstream", "downstream"]
    max_depth: int
    elapsed_ms: float
    nodes: list[EntitySummary]
    paths: list[LineagePath]


class ImpactAnalysisResponse(BaseModel):
    """Downstream impact grouped by datasets, metrics, dashboards, and other assets."""

    root: EntitySummary
    max_depth: int
    datasets: list[EntitySummary] = Field(default_factory=list)
    business_metrics: list[EntitySummary] = Field(default_factory=list)
    dashboards: list[EntitySummary] = Field(default_factory=list)
    other: list[EntitySummary] = Field(default_factory=list)
    total_impacted: int


class StaleEntityInfo(BaseModel):
    """Entity past its freshness TTL or soft-marked stale."""

    entity: EntitySummary
    stale_by_seconds: float


class ProviderFreshnessSummary(BaseModel):
    """Per-provider latest retrieval timestamp."""

    provider: str
    provenance_count: int
    latest_retrieved_at: datetime | None


class FreshnessReportResponse(BaseModel):
    """Overall freshness and staleness summary for the context graph."""

    total_entities: int
    active_entities: int
    stale_entities: int
    stale_items: list[StaleEntityInfo] = Field(default_factory=list)
    providers: list[ProviderFreshnessSummary] = Field(default_factory=list)


class SyncRequest(BaseModel):
    """Optional target filter for POST /api/v1/context/sync."""

    data_source_id: UUID | None = None
    metadata_provider_id: UUID | None = None
    stale_after_seconds: int | None = Field(default=None, ge=1, le=2592000)


class SyncRunResponse(BaseModel):
    """Audit record for a context graph sync run."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    target_kind: str
    target_id: UUID | None
    target_name: str | None
    status: str
    entities_upserted: int
    relationships_upserted: int
    provenance_added: int
    stale_marked: int
    errors: list[str]
    started_at: datetime
    finished_at: datetime | None
    duration_ms: float | None
