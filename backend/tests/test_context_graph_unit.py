"""Unit tests for CECG canonical resolution, merging, hashing, and mappers."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from app.context_graph.ingestion.canonical import (
    cap_raw_payload,
    compute_raw_hash,
    make_canonical_key,
    merge_attributes,
    merge_description,
)
from app.context_graph.ingestion.mappers import (
    map_metadata_assets_to_graph,
    map_scan_result_to_graph,
)
from app.database.base.capabilities import DatabaseCapabilities
from app.database.base.models import (
    ColumnInfo,
    ForeignKey,
    SchemaInfo,
    TableSchema,
    ViewDefinition,
)
from app.database.connection.models import DataSource
from app.database.discovery.scanner import ScanResult
from app.metadata.base.models import (
    GlossaryTerm,
    LineageEdge,
    LineageGraph,
    MetadataAsset,
    Owner,
    SchemaField,
)


def test_canonical_key_converges_across_sources() -> None:
    """Identical datasets from OpenMetadata, DataHub, and DB adapters share one canonical_key."""
    om_key = make_canonical_key("dataset", "demo_pg.demo_ecommerce.core.customers")
    dh_key = make_canonical_key(
        "dataset",
        "urn:li:dataset:(urn:li:dataPlatform:postgres,demo_ecommerce.core.customers,PROD)",
    )
    pg_key = make_canonical_key("dataset", "CORE.Customers")

    assert om_key == "dataset:core.customers"
    assert dh_key == "dataset:core.customers"
    assert pg_key == "dataset:core.customers"

    col_key = make_canonical_key("column", "demo_pg.demo_ecommerce.core.customers.EMAIL")
    assert col_key == "column:core.customers.email"


def test_merge_description_priority_and_non_lossy_preservation() -> None:
    """Higher priority catalog descriptions win while lower-priority comments are preserved."""
    desc, attrs = merge_description(
        existing_desc=None,
        existing_attrs={},
        incoming_desc="PG table comment",
        incoming_provider="postgres_adapter",
    )
    assert desc == "PG table comment"
    assert attrs["description_sources"] == {"postgres_adapter": "PG table comment"}

    # OpenMetadata overrides postgres_adapter, keeping postgres comment preserved
    desc, attrs = merge_description(
        existing_desc=desc,
        existing_attrs=attrs,
        incoming_desc="Curated catalog customer table",
        incoming_provider="openmetadata",
    )
    assert desc == "Curated catalog customer table"
    assert attrs["description_sources"]["postgres_adapter"] == "PG table comment"
    assert attrs["description_sources"]["openmetadata"] == "Curated catalog customer table"

    # Subsequent MySQL sync must not clobber OpenMetadata description
    desc, attrs = merge_description(
        existing_desc=desc,
        existing_attrs=attrs,
        incoming_desc="MySQL table comment",
        incoming_provider="mysql_adapter",
    )
    assert desc == "Curated catalog customer table"
    assert attrs["description_sources"]["mysql_adapter"] == "MySQL table comment"


def test_raw_hash_deterministic_and_payload_capped() -> None:
    """Hash ignores dict key order and cap_raw_payload truncates oversized payloads."""
    h1 = compute_raw_hash({"b": 2, "a": 1})
    h2 = compute_raw_hash({"a": 1, "b": 2})
    assert h1 == h2

    big = {"id": "123", "name": "huge", "blob": "x" * 15000}
    capped = cap_raw_payload(big, max_bytes=1024)
    assert capped["_truncated"] is True
    assert capped["_original_bytes"] > 1024
    assert capped["name"] == "huge"


def test_merge_attributes_accumulates_lists() -> None:
    """List attributes merge without duplicates across sync sources."""
    merged = merge_attributes(
        {"dialects": ["postgresql"], "row_estimate": 100},
        {"dialects": ["mysql", "postgresql"], "tags": ["PII.Sensitive"]},
    )
    assert merged["dialects"] == ["postgresql", "mysql"]
    assert merged["tags"] == ["PII.Sensitive"]


def test_map_scan_result_to_graph_builds_schema_dataset_column_fk_and_view_lineage() -> None:
    """Database ScanResult maps into database, schema, dataset, column, and lineage edges."""
    ds_id = uuid4()
    ds = DataSource(
        id=ds_id,
        name="demo-postgres",
        dialect="postgresql",
        host="demo-pg",
        port=5432,
        database="demo_ecommerce",
        username="readonly",
        encrypted_password="enc",
    )
    scan = ScanResult(
        data_source_id=ds_id,
        dialect="postgresql",
        capabilities=DatabaseCapabilities(dialect="postgresql"),
        schemas=[SchemaInfo(name="core"), SchemaInfo(name="analytics")],
        tables=[
            TableSchema(
                schema_name="core",
                table_name="customers",
                kind="table",
                description="Customers master",
                row_estimate=120,
                columns=[
                    ColumnInfo(
                        name="customer_id",
                        data_type="integer",
                        normalized_type="integer",
                        nullable=False,
                        is_pk=True,
                        ordinal=1,
                    )
                ],
                primary_keys=["customer_id"],
                foreign_keys=[],
            ),
            TableSchema(
                schema_name="analytics",
                table_name="customer_view",
                kind="view",
                description="View over customers",
                columns=[
                    ColumnInfo(
                        name="customer_id",
                        data_type="integer",
                        normalized_type="integer",
                        nullable=False,
                        is_pk=False,
                        ordinal=1,
                    )
                ],
                primary_keys=[],
                foreign_keys=[],
            ),
        ],
        views=[
            ViewDefinition(
                schema_name="analytics",
                name="customer_view",
                definition="SELECT customer_id FROM core.customers",
                description="View over customers",
            )
        ],
        relationships=[
            ForeignKey(
                constraint_name="fk_view_customer",
                source_schema="analytics",
                source_table="customer_view",
                source_column="customer_id",
                target_schema="core",
                target_table="customers",
                target_column="customer_id",
            )
        ],
        warnings=[],
        elapsed_ms=12.5,
        scanned_at=datetime.now(UTC),
    )

    batch = map_scan_result_to_graph(scan, ds)
    keys = {e.canonical_key for e in batch.entities}
    assert "database:demo_ecommerce" in keys
    assert "schema:core" in keys
    assert "dataset:core.customers" in keys
    assert "column:core.customers.customer_id" in keys
    assert "dataset:analytics.customer_view" in keys

    rel_triples = {(r.source_key, r.type, r.target_key) for r in batch.relationships}
    assert ("schema:core", "CONTAINS", "dataset:core.customers") in rel_triples
    assert ("dataset:core.customers", "STORED_IN", "database:demo_ecommerce") in rel_triples
    assert (
        "dataset:core.customers",
        "CONTAINS",
        "column:core.customers.customer_id",
    ) in rel_triples
    assert (
        "dataset:analytics.customer_view",
        "REFERENCES",
        "dataset:core.customers",
    ) in rel_triples
    assert (
        "dataset:analytics.customer_view",
        "DERIVED_FROM",
        "dataset:core.customers",
    ) in rel_triples


def test_map_metadata_assets_preserves_owners_tags_glossary_and_lineage_direction() -> None:
    """MetadataAsset and LineageGraph map to owners, policies, glossary terms, and DERIVED_FROM."""
    now = datetime.now(UTC)
    term = GlossaryTerm(
        id="t1",
        name="Active User",
        fully_qualified_name="Business Glossary.Active User",
        glossary_name="Business Glossary",
        description="User with activity in past 30 days",
        provider="openmetadata",
        provider_asset_id="t1",
        retrieved_at=now,
    )
    asset = MetadataAsset(
        id="openmetadata:a1",
        provider="openmetadata",
        provider_asset_id="a1",
        type="view",
        name="monthly_active_users",
        qualified_name="demo_pg.demo_ecommerce.analytics.monthly_active_users",
        description="Monthly active users",
        tags=["PII.None"],
        domain="Growth",
        owners=[Owner(id="o1", name="Analytics Team", display_name="Analytics Team", type="team")],
        glossary_terms=[term],
        schema_fields=[
            SchemaField(
                name="active_users",
                data_type="BIGINT",
                normalized_type="integer",
                tags=["KPI.Primary"],
                ordinal=1,
            )
        ],
        retrieval_path="mcp",
        retrieved_at=now,
    )
    lineage = LineageGraph(
        root_asset_id="openmetadata:a1",
        root_qualified_name="analytics.monthly_active_users",
        nodes=[asset],
        edges=[
            LineageEdge(
                source_asset_id="openmetadata:raw1",
                source_qualified_name="analytics.fact_user_activity",
                target_asset_id="openmetadata:a1",
                target_qualified_name="analytics.monthly_active_users",
                direction="upstream",
                provider="openmetadata",
                retrieved_at=now,
            )
        ],
        provider="openmetadata",
        retrieval_path="mcp",
        retrieved_at=now,
    )

    batch = map_metadata_assets_to_graph([asset], [lineage], [term], provider_name="openmetadata")
    keys = {e.canonical_key for e in batch.entities}
    assert "dataset:analytics.monthly_active_users" in keys
    assert "dataset:analytics.fact_user_activity" in keys
    assert "owner:analytics team" in keys
    assert "policy:kpi.primary" in keys
    assert "domain:growth" in keys
    assert "glossary_term:business glossary.active user" in keys

    rel_triples = {(r.source_key, r.type, r.target_key) for r in batch.relationships}
    assert (
        "dataset:analytics.monthly_active_users",
        "OWNED_BY",
        "owner:analytics team",
    ) in rel_triples
    assert (
        "dataset:analytics.monthly_active_users",
        "DEFINED_BY",
        "glossary_term:business glossary.active user",
    ) in rel_triples
    assert (
        "dataset:analytics.monthly_active_users",
        "DERIVED_FROM",
        "dataset:analytics.fact_user_activity",
    ) in rel_triples

    # Verify retrieval_path='mcp' carried over
    mau = next(
        e for e in batch.entities if e.canonical_key == "dataset:analytics.monthly_active_users"
    )
    assert mau.retrieval_path == "mcp"
