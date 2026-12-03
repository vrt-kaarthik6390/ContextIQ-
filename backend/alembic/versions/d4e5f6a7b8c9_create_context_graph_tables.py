"""Create CECG tables, trigram extension, and indexes.

Revision ID: d4e5f6a7b8c9
Revises: c900e87d7562
Create Date: 2026-12-03 23:25:00.000000+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision = "d4e5f6a7b8c9"
down_revision = "c900e87d7562"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create pg_trgm extension and CECG tables."""
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.create_table(
        "cg_entities",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("qualified_name", sa.String(length=512), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column(
            "attributes",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("canonical_key", sa.String(length=550), nullable=False),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "stale_after_seconds",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("86400"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "type IN ('database', 'schema', 'dataset', 'column', 'business_metric', "
            "'glossary_term', 'owner', 'dashboard', 'transformation', 'domain', "
            "'policy', 'document')",
            name="cg_entities_type_valid",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'stale', 'removed')",
            name="cg_entities_status_valid",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("canonical_key"),
    )
    op.create_index("ix_cg_entities_type_name", "cg_entities", ["type", "name"])
    op.create_index(
        "ix_cg_entities_qualified_name_trgm",
        "cg_entities",
        ["qualified_name"],
        postgresql_using="gin",
        postgresql_ops={"qualified_name": "gin_trgm_ops"},
    )
    op.create_index(
        "ix_cg_entities_name_trgm",
        "cg_entities",
        ["name"],
        postgresql_using="gin",
        postgresql_ops={"name": "gin_trgm_ops"},
    )

    op.create_table(
        "cg_relationships",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column(
            "attributes",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("inferred", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("confidence", sa.Float(), nullable=False, server_default=sa.text("1.0")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "type IN ('CONTAINS', 'STORED_IN', 'DERIVED_FROM', 'COMPUTED_FROM', 'DEFINED_BY', "
            "'OWNED_BY', 'USED_IN', 'TAGGED_WITH', 'GOVERNED_BY', 'RELATES_TO', 'REFERENCES')",
            name="cg_relationships_type_valid",
        ),
        sa.ForeignKeyConstraint(["source_id"], ["cg_entities.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["target_id"], ["cg_entities.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_id", "target_id", "type", name="uq_cg_rel_source_target_type"),
    )
    op.create_index("ix_cg_rel_source_type", "cg_relationships", ["source_id", "type"])
    op.create_index("ix_cg_rel_target_type", "cg_relationships", ["target_id", "type"])
    op.create_index("ix_cg_rel_type", "cg_relationships", ["type"])

    op.create_table(
        "cg_provenance",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("object_kind", sa.String(length=16), nullable=False),
        sa.Column("object_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("provider_asset_id", sa.String(length=512), nullable=False),
        sa.Column("retrieval_path", sa.String(length=16), nullable=False, server_default="native"),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("raw_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "raw_payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "object_kind IN ('entity', 'relationship')",
            name="cg_provenance_object_kind_valid",
        ),
        sa.CheckConstraint(
            "retrieval_path IN ('native', 'mcp')",
            name="cg_provenance_retrieval_path_valid",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_cg_prov_object", "cg_provenance", ["object_kind", "object_id"])
    op.create_index(
        "ix_cg_prov_dedup",
        "cg_provenance",
        ["object_kind", "object_id", "provider", "raw_hash"],
    )
    op.create_index(
        "ix_cg_prov_provider_retrieved",
        "cg_provenance",
        ["provider", "retrieved_at"],
    )

    op.create_table(
        "cg_sync_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("target_kind", sa.String(length=32), nullable=False),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("target_name", sa.String(length=120), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="running"),
        sa.Column("entities_upserted", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "relationships_upserted",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("provenance_added", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("stale_marked", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "errors",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    """Drop CECG tables."""
    op.drop_table("cg_sync_runs")
    op.drop_index("ix_cg_prov_provider_retrieved", table_name="cg_provenance")
    op.drop_index("ix_cg_prov_dedup", table_name="cg_provenance")
    op.drop_index("ix_cg_prov_object", table_name="cg_provenance")
    op.drop_table("cg_provenance")
    op.drop_index("ix_cg_rel_type", table_name="cg_relationships")
    op.drop_index("ix_cg_rel_target_type", table_name="cg_relationships")
    op.drop_index("ix_cg_rel_source_type", table_name="cg_relationships")
    op.drop_table("cg_relationships")
    op.drop_index("ix_cg_entities_name_trgm", table_name="cg_entities")
    op.drop_index("ix_cg_entities_qualified_name_trgm", table_name="cg_entities")
    op.drop_index("ix_cg_entities_type_name", table_name="cg_entities")
    op.drop_table("cg_entities")
