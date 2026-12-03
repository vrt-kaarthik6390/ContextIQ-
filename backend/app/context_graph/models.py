"""SQLAlchemy ORM models for the Canonical Enterprise Context Graph (CECG) in PostgreSQL."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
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

ENTITY_TYPES = (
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
)

RELATIONSHIP_TYPES = (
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
)

ENTITY_STATUSES = ("active", "stale", "removed")


class CGEntity(Base):
    """Canonical entity node in the ContextIQ Enterprise Context Graph."""

    __tablename__ = "cg_entities"
    __table_args__ = (
        CheckConstraint(
            f"type IN {ENTITY_TYPES!r}",
            name="cg_entities_type_valid",
        ),
        CheckConstraint(
            f"status IN {ENTITY_STATUSES!r}",
            name="cg_entities_status_valid",
        ),
        Index("ix_cg_entities_type_name", "type", "name"),
        Index(
            "ix_cg_entities_qualified_name_trgm",
            "qualified_name",
            postgresql_using="gin",
            postgresql_ops={"qualified_name": "gin_trgm_ops"},
        ),
        Index(
            "ix_cg_entities_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    qualified_name: Mapped[str] = mapped_column(String(512), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    canonical_key: Mapped[str] = mapped_column(String(550), unique=True, nullable=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    stale_after_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=86400)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    @property
    def is_stale(self) -> bool:
        """Return True if marked stale/removed or past its configured freshness TTL."""
        if self.status in ("stale", "removed"):
            return True
        ref_time = self.last_seen_at or self.last_synced_at or self.updated_at
        if ref_time is None:
            return False
        if ref_time.tzinfo is None:
            ref_time = ref_time.replace(tzinfo=UTC)
        return datetime.now(UTC) > ref_time + timedelta(seconds=self.stale_after_seconds)


class CGRelationship(Base):
    """Typed directed edge between two CECG entities."""

    __tablename__ = "cg_relationships"
    __table_args__ = (
        CheckConstraint(
            f"type IN {RELATIONSHIP_TYPES!r}",
            name="cg_relationships_type_valid",
        ),
        UniqueConstraint("source_id", "target_id", "type", name="uq_cg_rel_source_target_type"),
        Index("ix_cg_rel_source_type", "source_id", "type"),
        Index("ix_cg_rel_target_type", "target_id", "type"),
        Index("ix_cg_rel_type", "type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("cg_entities.id", ondelete="CASCADE"),
        nullable=False,
    )
    target_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("cg_entities.id", ondelete="CASCADE"),
        nullable=False,
    )
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    inferred: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class CGProvenance(Base):
    """Multi-source provenance and evidence attached to an entity or relationship."""

    __tablename__ = "cg_provenance"
    __table_args__ = (
        CheckConstraint(
            "object_kind IN ('entity', 'relationship')",
            name="cg_provenance_object_kind_valid",
        ),
        CheckConstraint(
            "retrieval_path IN ('native', 'mcp')",
            name="cg_provenance_retrieval_path_valid",
        ),
        Index("ix_cg_prov_object", "object_kind", "object_id"),
        Index("ix_cg_prov_dedup", "object_kind", "object_id", "provider", "raw_hash"),
        Index("ix_cg_prov_provider_retrieved", "provider", "retrieved_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    object_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    object_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_asset_id: Mapped[str] = mapped_column(String(512), nullable=False)
    retrieval_path: Mapped[str] = mapped_column(String(16), nullable=False, default="native")
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    raw_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class CGSyncRun(Base):
    """Execution audit log for context graph synchronization jobs."""

    __tablename__ = "cg_sync_runs"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    target_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    target_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    entities_upserted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    relationships_upserted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    provenance_added: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stale_marked: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    errors: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
