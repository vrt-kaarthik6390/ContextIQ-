"""SQLAlchemy ORM models for ContextIQ's business semantics and governance layer."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

GOVERNANCE_STATUSES = ("draft", "in_review", "approved", "deprecated")
SENSITIVITY_CLASSES = ("public", "internal", "confidential", "pii")
OWNER_ROLES = ("owner", "steward")
OWNER_TYPES = ("team", "person")
CONFLICT_TYPES = (
    "conflicting_definition",
    "cross_provider_mismatch",
    "deprecated_referenced",
    "missing_owner",
    "stale_source",
)
CONFLICT_STATUSES = ("open", "resolved", "accepted")
CONFLICT_SEVERITIES = ("low", "medium", "high", "critical")


class GovOwner(Base):
    """Canonical owner or steward (team or person) linked to CECG owner node."""

    __tablename__ = "gov_owners"
    __table_args__ = (
        CheckConstraint(f"owner_type IN {OWNER_TYPES!r}", name="gov_owners_type_valid"),
        CheckConstraint(f"role IN {OWNER_ROLES!r}", name="gov_owners_role_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    entity_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("cg_entities.id", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(160), unique=True, nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    owner_type: Mapped[str] = mapped_column(String(32), nullable=False, default="team")
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="owner")
    contact: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_provider: Mapped[str] = mapped_column(String(64), nullable=False, default="local")
    field_origins: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class GovGlossaryTerm(Base):
    """Governed business glossary term supporting synonyms, status, and multi-provider tracking."""

    __tablename__ = "gov_glossary_terms"
    __table_args__ = (
        CheckConstraint(f"status IN {GOVERNANCE_STATUSES!r}", name="gov_glossary_status_valid"),
        Index("ix_gov_glossary_norm_name", "normalized_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    entity_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("cg_entities.id", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(200), nullable=False)
    glossary_name: Mapped[str] = mapped_column(
        String(160), nullable=False, default="Business Glossary"
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    synonyms: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    related_term_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    linked_dataset_keys: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("gov_owners.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_provider: Mapped[str] = mapped_column(String(64), nullable=False, default="local")
    provider_asset_id: Mapped[str | None] = mapped_column(String(512), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    approved_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("gov_glossary_terms.id", ondelete="SET NULL"),
        nullable=True,
    )
    field_origins: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    pending_catalog_updates: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class GovMetric(Base):
    """Governed business metric with formula, SQL dialect expression, ownership, and lifecycle."""

    __tablename__ = "gov_metrics"
    __table_args__ = (
        CheckConstraint(f"status IN {GOVERNANCE_STATUSES!r}", name="gov_metrics_status_valid"),
        Index("ix_gov_metrics_norm_name", "normalized_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    entity_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("cg_entities.id", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(200), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    formula_text: Mapped[str] = mapped_column(Text, nullable=False)
    sql_expression: Mapped[str | None] = mapped_column(Text, nullable=True)
    sql_dialect: Mapped[str | None] = mapped_column(String(32), nullable=True)
    grain: Mapped[str | None] = mapped_column(String(120), nullable=True)
    time_dimension: Mapped[str | None] = mapped_column(String(120), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    domain: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_provider: Mapped[str] = mapped_column(String(64), nullable=False, default="local")
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("gov_owners.id", ondelete="SET NULL"),
        nullable=True,
    )
    steward_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("gov_owners.id", ondelete="SET NULL"),
        nullable=True,
    )
    glossary_term_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    depends_on_metric_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    approved_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("gov_metrics.id", ondelete="SET NULL"),
        nullable=True,
    )
    field_origins: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class GovMetricSource(Base):
    """Links a metric to underlying CECG datasets/columns (creates COMPUTED_FROM edges)."""

    __tablename__ = "gov_metric_sources"
    __table_args__ = (
        UniqueConstraint(
            "metric_id",
            "dataset_qualified_name",
            "column_name",
            name="uq_gov_metric_source_col",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    metric_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("gov_metrics.id", ondelete="CASCADE"),
        nullable=False,
    )
    dataset_entity_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("cg_entities.id", ondelete="SET NULL"),
        nullable=True,
    )
    column_entity_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("cg_entities.id", ondelete="SET NULL"),
        nullable=True,
    )
    dataset_qualified_name: Mapped[str] = mapped_column(String(512), nullable=False)
    column_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    role: Mapped[str] = mapped_column(String(64), nullable=False, default="input")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class GovPolicy(Base):
    """Data governance & sensitivity policy attached to classes or specific entities."""

    __tablename__ = "gov_policies"
    __table_args__ = (
        CheckConstraint(
            f"sensitivity_class IN {SENSITIVITY_CLASSES!r}",
            name="gov_policies_sensitivity_valid",
        ),
        CheckConstraint(f"status IN {GOVERNANCE_STATUSES!r}", name="gov_policies_status_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    entity_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("cg_entities.id", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    sensitivity_class: Mapped[str] = mapped_column(String(32), nullable=False, default="internal")
    rule_text: Mapped[str] = mapped_column(Text, nullable=False)
    applies_to_classes: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    applies_to_entities: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("gov_owners.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_provider: Mapped[str] = mapped_column(String(64), nullable=False, default="local")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="approved")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class GovClassification(Base):
    """Explicit or inferred sensitivity classification for a CECG dataset or column."""

    __tablename__ = "gov_classifications"
    __table_args__ = (
        CheckConstraint(
            f"sensitivity_class IN {SENSITIVITY_CLASSES!r}",
            name="gov_classifications_sensitivity_valid",
        ),
        UniqueConstraint("qualified_name", "source_provider", name="uq_gov_class_qn_provider"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    entity_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("cg_entities.id", ondelete="SET NULL"),
        nullable=True,
    )
    qualified_name: Mapped[str] = mapped_column(String(512), nullable=False)
    sensitivity_class: Mapped[str] = mapped_column(String(32), nullable=False)
    pii_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    inferred: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    source_provider: Mapped[str] = mapped_column(String(64), nullable=False, default="local")
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class GovApprovalHistory(Base):
    """Immutable audit trail of status transitions on metrics, glossary terms, and policies."""

    __tablename__ = "gov_approvals_history"
    __table_args__ = (
        CheckConstraint(
            "object_kind IN ('metric', 'glossary_term', 'policy')",
            name="gov_approvals_object_kind_valid",
        ),
        Index("ix_gov_approvals_object", "object_kind", "object_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    object_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    object_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    changed_by: Mapped[str] = mapped_column(String(160), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class GovConflict(Base):
    """First-class governance conflict record with evidence and resolution state."""

    __tablename__ = "gov_conflicts"
    __table_args__ = (
        CheckConstraint(f"conflict_type IN {CONFLICT_TYPES!r}", name="gov_conflicts_type_valid"),
        CheckConstraint(f"status IN {CONFLICT_STATUSES!r}", name="gov_conflicts_status_valid"),
        CheckConstraint(f"severity IN {CONFLICT_SEVERITIES!r}", name="gov_conflicts_sev_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    conflict_key: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    conflict_type: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False, default="medium")
    involved_objects: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    suggested_resolution: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    winning_object_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    resolved_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    resolution_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
