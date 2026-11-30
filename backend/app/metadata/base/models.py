"""Normalized Pydantic v2 models for enterprise metadata across providers."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.database.base.models import NormalizedType


class MetadataConnectionTestResult(BaseModel):
    """Connectivity check outcome for a metadata catalog provider."""

    ok: bool
    provider: str
    latency_ms: float
    version: str | None = None
    detail: str | None = None


class Owner(BaseModel):
    """Owner user or team associated with a metadata asset."""

    id: str | None = None
    name: str
    display_name: str | None = None
    type: Literal["user", "team"] = "team"
    email: str | None = None


class GlossaryTerm(BaseModel):
    """Business glossary term with provenance preserved."""

    id: str | None = None
    name: str
    fully_qualified_name: str | None = None
    glossary_name: str | None = None
    description: str | None = None
    synonyms: list[str] = Field(default_factory=list)
    provider: str
    provider_asset_id: str
    retrieved_at: datetime
    raw: dict[str, Any] = Field(default_factory=dict)


class SchemaField(BaseModel):
    """Normalized column/field metadata with tags and canonical data type."""

    name: str
    data_type: str
    normalized_type: NormalizedType = "other"
    nullable: bool = True
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    ordinal: int = 1


class ColumnLineageMapping(BaseModel):
    """Optional column-level lineage transformation mapping."""

    source_columns: list[str]
    target_column: str
    transformation: str | None = None


class LineageEdge(BaseModel):
    """Directed lineage relationship between two catalog assets."""

    source_asset_id: str
    source_qualified_name: str
    target_asset_id: str
    target_qualified_name: str
    direction: Literal["upstream", "downstream"] = "upstream"
    column_mappings: list[ColumnLineageMapping] = Field(default_factory=list)
    provider: str
    retrieved_at: datetime
    raw: dict[str, Any] = Field(default_factory=dict)


class QualityStatus(BaseModel):
    """Data quality test summary for a metadata asset."""

    asset_id: str
    status: Literal["passing", "failing", "warning", "unknown"] = "unknown"
    total_tests: int = 0
    passed_tests: int = 0
    failed_tests: int = 0
    last_run_at: datetime | None = None
    details: list[dict[str, Any]] = Field(default_factory=list)
    provider: str
    retrieved_at: datetime
    raw: dict[str, Any] = Field(default_factory=dict)


class MetadataAsset(BaseModel):
    """Canonical metadata asset representation with full provenance."""

    id: str
    provider: str
    provider_asset_id: str
    type: str
    name: str
    qualified_name: str
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    domain: str | None = None
    owners: list[Owner] = Field(default_factory=list)
    glossary_terms: list[GlossaryTerm] = Field(default_factory=list)
    schema_fields: list[SchemaField] = Field(default_factory=list)
    retrieval_path: Literal["mcp", "native"] | None = None
    retrieved_at: datetime
    raw: dict[str, Any] = Field(default_factory=dict)


class LineageGraph(BaseModel):
    """Normalized lineage graph centered on a metadata asset."""

    root_asset_id: str
    root_qualified_name: str
    nodes: list[MetadataAsset] = Field(default_factory=list)
    edges: list[LineageEdge] = Field(default_factory=list)
    provider: str
    retrieval_path: Literal["mcp", "native"] | None = None
    retrieved_at: datetime
