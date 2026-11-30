"""Unit tests for metadata models, normalization, capabilities, and DataHub fixtures."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.metadata.base.adapter import UnsupportedOperation
from app.metadata.base.capabilities import ProviderCapabilities
from app.metadata.base.models import MetadataAsset
from app.metadata.normalization.asset_normalizer import (
    normalize_datahub_asset,
    normalize_openmetadata_asset,
    normalize_qualified_name,
)
from app.metadata.normalization.lineage_normalizer import normalize_openmetadata_lineage
from app.metadata.providers.datahub.adapter import DataHubAdapter
from app.metadata.providers.datahub.client import DataHubClient
from tests.fixtures.datahub_fixtures import build_datahub_mock_transport


def test_normalize_qualified_name_across_providers() -> None:
    """OpenMetadata FQNs, DataHub URNs, and local names resolve to `<schema>.<table>`."""
    assert (
        normalize_qualified_name("demo_pg.demo_ecommerce.analytics.monthly_active_users")
        == "analytics.monthly_active_users"
    )
    assert (
        normalize_qualified_name(
            "urn:li:dataset:(urn:li:dataPlatform:postgres,demo_ecommerce.core.customers,PROD)"
        )
        == "core.customers"
    )
    assert normalize_qualified_name("Core.Customers") == "core.customers"


def test_openmetadata_asset_and_lineage_normalization_preserves_provenance() -> None:
    """OpenMetadata golden JSON maps to MetadataAsset and LineageGraph with provenance."""
    ts = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    raw_table = {
        "id": "11111111-1111-1111-1111-111111111111",
        "name": "monthly_active_users",
        "fullyQualifiedName": "demo_pg.demo_ecommerce.analytics.monthly_active_users",
        "tableType": "View",
        "description": "Monthly distinct active customers from product events",
        "owners": [{"id": "team-1", "name": "Analytics Team", "type": "team"}],
        "tags": [
            {
                "tagFQN": "Business Glossary.Active User",
                "name": "Active User",
                "source": "Glossary",
                "description": "Distinct active customer",
            }
        ],
        "columns": [
            {
                "name": "activity_month",
                "dataType": "DATE",
                "dataTypeDisplay": "date",
                "constraint": "NULL",
                "ordinalPosition": 1,
                "tags": [],
            },
            {
                "name": "active_users",
                "dataType": "BIGINT",
                "dataTypeDisplay": "bigint",
                "constraint": "NULL",
                "ordinalPosition": 2,
                "tags": [],
            },
        ],
    }

    asset = normalize_openmetadata_asset(raw_table, retrieved_at=ts)
    assert isinstance(asset, MetadataAsset)
    assert asset.provider == "openmetadata"
    assert asset.provider_asset_id == "11111111-1111-1111-1111-111111111111"
    assert asset.retrieved_at == ts
    assert asset.raw == raw_table
    assert asset.type == "view"
    assert asset.qualified_name == "analytics.monthly_active_users"
    assert [o.name for o in asset.owners] == ["Analytics Team"]
    assert [t.name for t in asset.glossary_terms] == ["Active User"]
    assert [f.normalized_type for f in asset.schema_fields] == ["date", "integer"]

    upstream_id = "22222222-2222-2222-2222-222222222222"
    raw_lineage = {
        "entity": raw_table,
        "nodes": {
            upstream_id: {
                "entity": {
                    "id": upstream_id,
                    "name": "fact_user_activity",
                    "fullyQualifiedName": "demo_pg.demo_ecommerce.analytics.fact_user_activity",
                    "tableType": "Regular",
                }
            }
        },
        "upstreamEdges": [
            {
                "fromEntity": {"id": upstream_id, "type": "table"},
                "toEntity": {"id": asset.provider_asset_id, "type": "table"},
                "lineageDetails": {
                    "columnsLineage": [
                        {
                            "fromColumns": [
                                "demo_pg.demo_ecommerce.analytics.fact_user_activity.customer_id"
                            ],
                            "toColumn": (
                                "demo_pg.demo_ecommerce.analytics.monthly_active_users.active_users"
                            ),
                            "function": "COUNT(DISTINCT)",
                        }
                    ]
                },
            }
        ],
        "downstreamEdges": [],
    }
    graph = normalize_openmetadata_lineage(asset, raw_lineage, retrieved_at=ts)
    assert graph.provider == "openmetadata"
    assert len(graph.edges) == 1
    assert graph.edges[0].source_qualified_name == "analytics.fact_user_activity"
    assert graph.edges[0].target_qualified_name == "analytics.monthly_active_users"
    assert graph.edges[0].column_mappings[0].target_column == "active_users"


async def test_datahub_adapter_fixture_suite_and_unsupported_quality() -> None:
    """DataHubAdapter (fixture-tested, NOT live-tested) normalizes fixtures consistently."""
    client = DataHubClient(
        base_url="http://datahub.mock",
        token="mock-token",
        transport=build_datahub_mock_transport(),
    )
    async with DataHubAdapter(client=client) as adapter:
        assert adapter.provider_name == "datahub"
        assert isinstance(adapter.capabilities, ProviderCapabilities)
        assert adapter.capabilities.lineage is True
        assert adapter.capabilities.quality is False

        conn = await adapter.test_connection()
        assert conn.ok is True
        assert conn.version == "0.14.1"

        hits = await adapter.search_assets("monthly_active_users")
        assert len(hits) == 1
        mau = hits[0]
        assert mau.provider == "datahub"
        assert mau.qualified_name == "analytics.monthly_active_users"
        assert mau.owners[0].name == "Analytics Team"
        assert mau.glossary_terms[0].name == "Active User"
        assert mau.raw["urn"].startswith("urn:li:dataset:")

        customers = await adapter.get_asset("core.customers")
        email_field = next(f for f in customers.schema_fields if f.name == "email")
        assert "PII.Sensitive" in email_field.tags

        lineage = await adapter.get_lineage("analytics.monthly_active_users")
        assert any(e.source_qualified_name == "analytics.fact_user_activity" for e in lineage.edges)

        terms = await adapter.get_glossary_terms("Active")
        assert [t.name for t in terms] == ["Active User"]

        with pytest.raises(UnsupportedOperation):
            await adapter.get_quality_status(mau.id)


def test_datahub_direct_normalization_provenance() -> None:
    """DataHub asset normalization preserves URN, timestamp, and raw payload."""
    from tests.fixtures.datahub_fixtures import DATAHUB_CUSTOMERS_ENTITY

    ts = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    asset = normalize_datahub_asset(DATAHUB_CUSTOMERS_ENTITY, retrieved_at=ts)
    assert asset.provider == "datahub"
    assert asset.provider_asset_id == DATAHUB_CUSTOMERS_ENTITY["urn"]
    assert asset.retrieved_at == ts
    assert asset.raw == DATAHUB_CUSTOMERS_ENTITY
    assert asset.qualified_name == "core.customers"
