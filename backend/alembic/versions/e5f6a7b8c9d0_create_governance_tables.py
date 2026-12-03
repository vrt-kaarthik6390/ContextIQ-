"""Create governance tables (owners, glossary, metrics, policies, classifications, conflicts).

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-03 23:55:00.000000+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "e5f6a7b8c9d0"
down_revision = "d4e5f6a7b8c9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create Phase 5 governance tables and constraints."""
    op.create_table(
        "gov_owners",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("normalized_name", sa.String(length=160), nullable=False),
        sa.Column("display_name", sa.String(length=200), nullable=True),
        sa.Column("owner_type", sa.String(length=32), nullable=False, server_default="team"),
        sa.Column("role", sa.String(length=32), nullable=False, server_default="owner"),
        sa.Column("contact", sa.String(length=255), nullable=True),
        sa.Column("source_provider", sa.String(length=64), nullable=False, server_default="local"),
        sa.Column(
            "field_origins",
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
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("owner_type IN ('team', 'person')", name="gov_owners_type_valid"),
        sa.CheckConstraint("role IN ('owner', 'steward')", name="gov_owners_role_valid"),
        sa.ForeignKeyConstraint(["entity_id"], ["cg_entities.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("normalized_name"),
    )

    op.create_table(
        "gov_glossary_terms",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("normalized_name", sa.String(length=200), nullable=False),
        sa.Column(
            "glossary_name",
            sa.String(length=160),
            nullable=False,
            server_default="Business Glossary",
        ),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "synonyms",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "related_term_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "linked_dataset_keys",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source_provider", sa.String(length=64), nullable=False, server_default="local"),
        sa.Column("provider_asset_id", sa.String(length=512), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("approved_by", sa.String(length=160), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "field_origins",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "pending_catalog_updates",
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
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'in_review', 'approved', 'deprecated')",
            name="gov_glossary_status_valid",
        ),
        sa.ForeignKeyConstraint(["entity_id"], ["cg_entities.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["owner_id"], ["gov_owners.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["superseded_by"], ["gov_glossary_terms.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_gov_glossary_norm_name", "gov_glossary_terms", ["normalized_name"])

    op.create_table(
        "gov_metrics",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("normalized_name", sa.String(length=200), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("formula_text", sa.Text(), nullable=False),
        sa.Column("sql_expression", sa.Text(), nullable=True),
        sa.Column("sql_dialect", sa.String(length=32), nullable=True),
        sa.Column("grain", sa.String(length=120), nullable=True),
        sa.Column("time_dimension", sa.String(length=120), nullable=True),
        sa.Column("unit", sa.String(length=64), nullable=True),
        sa.Column("domain", sa.String(length=120), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("effective_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_provider", sa.String(length=64), nullable=False, server_default="local"),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("steward_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "glossary_term_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "depends_on_metric_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("approved_by", sa.String(length=160), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "field_origins",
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
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'in_review', 'approved', 'deprecated')",
            name="gov_metrics_status_valid",
        ),
        sa.ForeignKeyConstraint(["entity_id"], ["cg_entities.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["owner_id"], ["gov_owners.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["steward_id"], ["gov_owners.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["superseded_by"], ["gov_metrics.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_gov_metrics_norm_name", "gov_metrics", ["normalized_name"])

    op.create_table(
        "gov_metric_sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("metric_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dataset_entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("column_entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("dataset_qualified_name", sa.String(length=512), nullable=False),
        sa.Column("column_name", sa.String(length=128), nullable=True),
        sa.Column("role", sa.String(length=64), nullable=False, server_default="input"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["column_entity_id"], ["cg_entities.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["dataset_entity_id"], ["cg_entities.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["metric_id"], ["gov_metrics.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "metric_id",
            "dataset_qualified_name",
            "column_name",
            name="uq_gov_metric_source_col",
        ),
    )

    op.create_table(
        "gov_policies",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("normalized_name", sa.String(length=200), nullable=False),
        sa.Column(
            "sensitivity_class",
            sa.String(length=32),
            nullable=False,
            server_default="internal",
        ),
        sa.Column("rule_text", sa.Text(), nullable=False),
        sa.Column(
            "applies_to_classes",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "applies_to_entities",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source_provider", sa.String(length=64), nullable=False, server_default="local"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="approved"),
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
        sa.CheckConstraint(
            "sensitivity_class IN ('public', 'internal', 'confidential', 'pii')",
            name="gov_policies_sensitivity_valid",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'in_review', 'approved', 'deprecated')",
            name="gov_policies_status_valid",
        ),
        sa.ForeignKeyConstraint(["entity_id"], ["cg_entities.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["owner_id"], ["gov_owners.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("normalized_name"),
    )

    op.create_table(
        "gov_classifications",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("qualified_name", sa.String(length=512), nullable=False),
        sa.Column("sensitivity_class", sa.String(length=32), nullable=False),
        sa.Column("pii_type", sa.String(length=64), nullable=True),
        sa.Column("inferred", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("confidence", sa.Float(), nullable=False, server_default=sa.text("1.0")),
        sa.Column("source_provider", sa.String(length=64), nullable=False, server_default="local"),
        sa.Column(
            "evidence",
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
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "sensitivity_class IN ('public', 'internal', 'confidential', 'pii')",
            name="gov_classifications_sensitivity_valid",
        ),
        sa.ForeignKeyConstraint(["entity_id"], ["cg_entities.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("qualified_name", "source_provider", name="uq_gov_class_qn_provider"),
    )

    op.create_table(
        "gov_approvals_history",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("object_kind", sa.String(length=32), nullable=False),
        sa.Column("object_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("from_status", sa.String(length=32), nullable=True),
        sa.Column("to_status", sa.String(length=32), nullable=False),
        sa.Column("changed_by", sa.String(length=160), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column(
            "changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "object_kind IN ('metric', 'glossary_term', 'policy')",
            name="gov_approvals_object_kind_valid",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_gov_approvals_object",
        "gov_approvals_history",
        ["object_kind", "object_id"],
    )

    op.create_table(
        "gov_conflicts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conflict_key", sa.String(length=255), nullable=False),
        sa.Column("conflict_type", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=32), nullable=False, server_default="medium"),
        sa.Column(
            "involved_objects",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("suggested_resolution", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="open"),
        sa.Column("winning_object_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("resolved_by", sa.String(length=160), nullable=True),
        sa.Column("resolution_notes", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "detected_at",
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
        sa.CheckConstraint(
            "conflict_type IN ('conflicting_definition', 'cross_provider_mismatch', "
            "'deprecated_referenced', 'missing_owner', 'stale_source')",
            name="gov_conflicts_type_valid",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'resolved', 'accepted')",
            name="gov_conflicts_status_valid",
        ),
        sa.CheckConstraint(
            "severity IN ('low', 'medium', 'high', 'critical')",
            name="gov_conflicts_sev_valid",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conflict_key"),
    )


def downgrade() -> None:
    """Drop Phase 5 governance tables."""
    op.drop_table("gov_conflicts")
    op.drop_index("ix_gov_approvals_object", table_name="gov_approvals_history")
    op.drop_table("gov_approvals_history")
    op.drop_table("gov_classifications")
    op.drop_table("gov_policies")
    op.drop_table("gov_metric_sources")
    op.drop_index("ix_gov_metrics_norm_name", table_name="gov_metrics")
    op.drop_table("gov_metrics")
    op.drop_index("ix_gov_glossary_norm_name", table_name="gov_glossary_terms")
    op.drop_table("gov_glossary_terms")
    op.drop_table("gov_owners")
