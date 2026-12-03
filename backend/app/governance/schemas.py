"""Pydantic v2 schemas for business semantics, approvals, conflicts, and validation."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

GovernanceStatus = Literal["draft", "in_review", "approved", "deprecated"]
SensitivityClass = Literal["public", "internal", "confidential", "pii"]
OwnerRole = Literal["owner", "steward"]
OwnerType = Literal["team", "person"]
ConflictType = Literal[
    "conflicting_definition",
    "cross_provider_mismatch",
    "deprecated_referenced",
    "missing_owner",
    "stale_source",
]
ConflictStatus = Literal["open", "resolved", "accepted"]
ConflictSeverity = Literal["low", "medium", "high", "critical"]
AuthorityLevel = Literal["authoritative", "provisional", "unreliable"]


class OwnerCreate(BaseModel):
    """Payload to create or update a governance owner or steward."""

    name: str
    display_name: str | None = None
    owner_type: OwnerType = "team"
    role: OwnerRole = "owner"
    contact: str | None = None


class OwnerResponse(BaseModel):
    """Serialized owner record."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    entity_id: UUID | None
    name: str
    normalized_name: str
    display_name: str | None
    owner_type: OwnerType
    role: OwnerRole
    contact: str | None
    source_provider: str
    created_at: datetime
    updated_at: datetime


class GlossaryTermCreate(BaseModel):
    """Payload to create a governed business glossary term."""

    name: str
    glossary_name: str = "Business Glossary"
    description: str | None = None
    synonyms: list[str] = Field(default_factory=list)
    related_term_ids: list[UUID] = Field(default_factory=list)
    linked_dataset_keys: list[str] = Field(default_factory=list)
    owner_id: UUID | None = None
    status: GovernanceStatus = "draft"
    source_provider: str = "local"


class GlossaryTermUpdate(BaseModel):
    """Partial update payload for a glossary term (marks modified fields as local)."""

    description: str | None = None
    synonyms: list[str] | None = None
    related_term_ids: list[UUID] | None = None
    linked_dataset_keys: list[str] | None = None
    owner_id: UUID | None = None


class GlossaryTermResponse(BaseModel):
    """Serialized glossary term record."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    entity_id: UUID | None
    name: str
    normalized_name: str
    glossary_name: str
    description: str | None
    synonyms: list[str]
    related_term_ids: list[str]
    linked_dataset_keys: list[str]
    status: GovernanceStatus
    owner_id: UUID | None
    source_provider: str
    provider_asset_id: str | None
    version: int
    approved_by: str | None
    approved_at: datetime | None
    superseded_by: UUID | None
    field_origins: dict[str, str]
    pending_catalog_updates: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class MetricSourceInput(BaseModel):
    """Source dataset or column referenced by a business metric."""

    dataset_qualified_name: str
    column_name: str | None = None
    role: str = "input"


class MetricSourceResponse(BaseModel):
    """Serialized metric source link."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    metric_id: UUID
    dataset_entity_id: UUID | None
    column_entity_id: UUID | None
    dataset_qualified_name: str
    column_name: str | None
    role: str


class MetricCreate(BaseModel):
    """Payload to create a governed business metric."""

    name: str
    display_name: str | None = None
    description: str | None = None
    formula_text: str
    sql_expression: str | None = None
    sql_dialect: str | None = None
    grain: str | None = None
    time_dimension: str | None = None
    unit: str | None = None
    domain: str | None = None
    owner_id: UUID | None = None
    steward_id: UUID | None = None
    glossary_term_ids: list[UUID] = Field(default_factory=list)
    depends_on_metric_ids: list[UUID] = Field(default_factory=list)
    sources: list[MetricSourceInput] = Field(default_factory=list)
    status: GovernanceStatus = "draft"
    version: int = 1
    source_provider: str = "local"
    superseded_by: UUID | None = None


class MetricUpdate(BaseModel):
    """Partial metric update."""

    display_name: str | None = None
    description: str | None = None
    formula_text: str | None = None
    sql_expression: str | None = None
    sql_dialect: str | None = None
    grain: str | None = None
    time_dimension: str | None = None
    unit: str | None = None
    domain: str | None = None
    owner_id: UUID | None = None
    steward_id: UUID | None = None
    glossary_term_ids: list[UUID] | None = None
    superseded_by: UUID | None = None


class MetricResponse(BaseModel):
    """Serialized governed metric with computed source links."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    entity_id: UUID | None
    name: str
    normalized_name: str
    display_name: str
    description: str | None
    formula_text: str
    sql_expression: str | None
    sql_dialect: str | None
    grain: str | None
    time_dimension: str | None
    unit: str | None
    domain: str | None
    status: GovernanceStatus
    version: int
    effective_from: datetime | None
    effective_to: datetime | None
    source_provider: str
    owner_id: UUID | None
    steward_id: UUID | None
    glossary_term_ids: list[str]
    depends_on_metric_ids: list[str]
    approved_by: str | None
    approved_at: datetime | None
    superseded_by: UUID | None
    field_origins: dict[str, str]
    sources: list[MetricSourceResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class StatusTransitionRequest(BaseModel):
    """Payload for metric/glossary/policy status transitions."""

    to_status: GovernanceStatus
    changed_by: str = "system"
    comment: str | None = None
    superseded_by: UUID | None = None


class ApprovalHistoryResponse(BaseModel):
    """Serialized approval state change record."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    object_kind: Literal["metric", "glossary_term", "policy"]
    object_id: UUID
    from_status: str | None
    to_status: str
    changed_by: str
    comment: str | None
    changed_at: datetime


class PolicyCreate(BaseModel):
    """Payload to create or update a governance policy."""

    name: str
    sensitivity_class: SensitivityClass = "internal"
    rule_text: str
    applies_to_classes: list[str] = Field(default_factory=list)
    applies_to_entities: list[str] = Field(default_factory=list)
    owner_id: UUID | None = None
    status: GovernanceStatus = "approved"


class PolicyResponse(BaseModel):
    """Serialized governance policy."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    entity_id: UUID | None
    name: str
    normalized_name: str
    sensitivity_class: SensitivityClass
    rule_text: str
    applies_to_classes: list[str]
    applies_to_entities: list[str]
    owner_id: UUID | None
    source_provider: str
    status: GovernanceStatus
    created_at: datetime
    updated_at: datetime


class ConflictResponse(BaseModel):
    """Serialized governance conflict."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    conflict_key: str
    conflict_type: ConflictType
    severity: ConflictSeverity
    involved_objects: list[dict[str, Any]]
    evidence: dict[str, Any]
    suggested_resolution: str
    status: ConflictStatus
    winning_object_id: UUID | None
    resolved_by: str | None
    resolution_notes: str | None
    resolved_at: datetime | None
    detected_at: datetime
    updated_at: datetime


class ConflictResolveRequest(BaseModel):
    """Payload to resolve or accept a conflict."""

    status: Literal["resolved", "accepted"] = "resolved"
    winning_object_id: UUID | None = None
    resolved_by: str = "system"
    resolution_notes: str | None = None


class PiiDetectionResult(BaseModel):
    """PII classification outcome for a column."""

    qualified_name: str
    column_name: str
    pii_type: Literal["email", "phone", "name", "ip", "address"]
    sensitivity_class: SensitivityClass = "pii"
    inferred: bool = True
    confidence: float


class PolicyViolation(BaseModel):
    """Policy rule issue detected during context validation."""

    entity_identifier: str
    policy_name: str | None = None
    sensitivity_class: SensitivityClass
    reason: str
    inferred: bool = False
    confidence: float = 1.0


class EntityAssessment(BaseModel):
    """Per-entity authority breakdown inside GovernanceReport."""

    identifier: str
    entity_type: str | None = None
    authority_level: AuthorityLevel
    status: str | None = None
    has_owner: bool = False
    is_stale: bool = False
    reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ValidateContextRequest(BaseModel):
    """Request body for POST /api/v1/governance/validate."""

    entities: list[str] = Field(..., min_length=1)
    include_pii_scan: bool = True


class GovernanceReport(BaseModel):
    """Deterministic governance evaluation returned by validate_context()."""

    authority_level: AuthorityLevel
    reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    policy_violations: list[PolicyViolation] = Field(default_factory=list)
    conflicts: list[ConflictResponse] = Field(default_factory=list)
    inferred_pii: list[PiiDetectionResult] = Field(default_factory=list)
    assessments: list[EntityAssessment] = Field(default_factory=list)


class CatalogImportRequest(BaseModel):
    """Request body to import glossary terms, owners, and PII tags from catalog adapters."""

    provider_id: UUID | None = None


class CatalogImportResponse(BaseModel):
    """Summary counts from catalog import into governance tables."""

    provider: str
    owners_imported: int
    terms_imported: int
    classifications_imported: int
    conflicts_flagged: int
    local_edits_preserved: int
