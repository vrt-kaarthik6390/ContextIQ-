"""Unit tests covering validation, confidence, discovery, and metrics modules."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import httpx

from app.core.config import Settings
from app.database.base.capabilities import DatabaseCapabilities
from app.database.base.models import SchemaInfo, TableInfo, TableSchema, ViewDefinition
from app.database.discovery.schema_extractor import extract_schemas_and_tables
from app.database.execution.validator import validate_sql
from app.governance.confidence import compute_confidence
from app.governance.schemas import ConflictResponse
from app.governance.validation import ContextValidationInput, evaluate_context_bundle
from app.main import create_app


class _FakeAdapter:
    capabilities = DatabaseCapabilities(
        supports_schemas=True,
        view_definitions=True,
        foreign_keys=True,
        query_execution=True,
    )

    async def discover_schemas(self) -> list[SchemaInfo]:
        return [SchemaInfo(name="core"), SchemaInfo(name="raw")]

    async def discover_tables(self) -> list[TableInfo]:
        return [
            TableInfo(schema_name="core", name="orders", kind="table", row_estimate=10),
            TableInfo(schema_name="core", name="broken", kind="table", row_estimate=0),
            TableInfo(schema_name="raw", name="skip_me", kind="table", row_estimate=0),
        ]

    async def get_table_schema(self, schema_name: str, table_name: str) -> TableSchema:
        if table_name == "broken":
            raise RuntimeError("permission denied")
        return TableSchema(
            schema_name=schema_name,
            table_name=table_name,
            kind="table",
            columns=[],
            primary_keys=[],
            foreign_keys=[],
        )

    async def get_view_definitions(self) -> list[ViewDefinition]:
        return [
            ViewDefinition(schema_name="core", name="v_orders", definition="SELECT 1"),
            ViewDefinition(schema_name="raw", name="v_raw", definition="SELECT 2"),
        ]


async def test_extract_schemas_handles_table_failure_and_schema_filter() -> None:
    """Partial table inspection errors should emit warnings rather than crashing discovery."""
    adapter = _FakeAdapter()
    schemas, tables, views, warnings = await extract_schemas_and_tables(
        adapter, schemas=["core"]  # type: ignore[arg-type]
    )
    assert [s.name for s in schemas] == ["core"]
    assert [t.table_name for t in tables] == ["orders"]
    assert [v.name for v in views] == ["v_orders"]
    assert len(warnings) == 1
    assert "core.broken" in warnings[0]


def test_governance_validation_pii_violations_and_protected_policies() -> None:
    """Verify PII policy violations downgrade authority while explicit policy protects."""
    now = datetime.now(UTC)
    open_conflict = ConflictResponse(
        id=uuid.uuid4(),
        conflict_key="missing_owner:dataset:core.customers",
        conflict_type="missing_owner",
        severity="medium",
        involved_objects=[{"name": "core.customers"}],
        evidence={},
        suggested_resolution="Assign owner",
        status="open",
        winning_object_id=None,
        resolved_by=None,
        resolution_notes=None,
        resolved_at=None,
        detected_at=now,
        updated_at=now,
    )
    resolved_conflict = ConflictResponse(
        id=uuid.uuid4(),
        conflict_key="conflicting_definition:metric:rev",
        conflict_type="conflicting_definition",
        severity="medium",
        involved_objects=[{"name": "m1"}, {"name": "m2"}],
        evidence={},
        suggested_resolution="Use m1",
        status="resolved",
        winning_object_id=None,
        resolved_by="admin",
        resolution_notes="approved m1 wins",
        resolved_at=now,
        detected_at=now,
        updated_at=now,
    )

    unprotected = ContextValidationInput(
        identifier="core.customers",
        entity_type="dataset",
        governance_status="approved",
        has_owner=True,
        is_stale=False,
        open_conflicts=[open_conflict],
        resolved_conflicts=[resolved_conflict],
        classifications=[{"qualified_name": "core.customers.email", "sensitivity_class": "pii"}],
        columns=[("core.customers.phone", "phone"), ("core.customers.email", "email")],
        applicable_policies=[],
    )
    report = evaluate_context_bundle([unprotected], include_pii_scan=True)
    assert len(report.policy_violations) >= 2
    assert len(report.inferred_pii) == 1
    assert report.authority_level != "authoritative"

    protected = ContextValidationInput(
        identifier="analytics.dim_customers",
        entity_type="dataset",
        governance_status="approved",
        has_owner=True,
        is_stale=False,
        open_conflicts=[],
        resolved_conflicts=[],
        classifications=[
            {"qualified_name": "analytics.dim_customers.email", "sensitivity_class": "pii"}
        ],
        columns=[],
        applicable_policies=[("PII Masking Policy", "pii")],
    )
    clean_report = evaluate_context_bundle([protected], include_pii_scan=False)
    assert len(clean_report.policy_violations) == 0


def test_validator_pii_column_and_denied_table_paths() -> None:
    """SQL validator blocks denied tables, blocked PII columns, and malformed syntax."""
    allowlist = {
        "analytics.dim_customers": ["customer_id", "email", "country_code"],
        "core.orders": ["order_id", "status"],
    }
    res_denied = validate_sql(
        "SELECT order_id FROM core.orders LIMIT 5",
        dialect="postgres",
        schema_allowlist=allowlist,
        denied_tables=["core.orders"],
    )
    assert res_denied.ok is False

    res_pii = validate_sql(
        "SELECT customer_id, email FROM analytics.dim_customers LIMIT 5",
        dialect="postgres",
        schema_allowlist=allowlist,
        blocked_pii_columns=["analytics.dim_customers.email"],
    )
    assert res_pii.ok is False

    res_parse = validate_sql(
        "SELECT ((( FROM",
        dialect="postgres",
        schema_allowlist=allowlist,
    )
    assert res_parse.ok is False


def test_confidence_stale_and_unknown_branches() -> None:
    """Abstention and stale evidence produce bounded deterministic scores."""
    abstained = compute_confidence(
        decision="abstain",
        sources=[],
        conflicts=[],
    )
    assert abstained.score == 0.0
    assert abstained.status == "abstained"

    stale_res = compute_confidence(
        decision="answer",
        sources=[{"authority_level": "unreliable", "freshness": "stale"}],
        conflicts=[],
        stale_warnings_count=2,
        is_sql=False,
    )
    assert 0.0 <= stale_res.score <= 1.0
    assert stale_res.components.freshness_score < 0.5


async def test_prometheus_metrics_endpoint() -> None:
    """GET /metrics exposes Prometheus text exposition format."""
    app = create_app(
        settings=Settings(
            _env_file=None,
            APP_ENV="test",
            DATABASE_URL="postgresql+asyncpg://u:p@localhost:5432/db",
        )
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        h = await client.get("/health")
        assert h.status_code == 200
        m = await client.get("/metrics")
        assert m.status_code == 200
        assert "contextiq_http_requests_total" in m.text
