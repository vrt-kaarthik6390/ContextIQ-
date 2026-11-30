"""Parametrized integration suite verifying identical behavior on PostgreSQL and MySQL."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest

from app.database.adapters.mysql import MySQLAdapter
from app.database.adapters.postgres import PostgresAdapter
from app.database.base.adapter import DatabaseAdapter, QueryExecutionError
from app.database.base.models import ConnectionConfig
from app.database.discovery.scanner import SchemaScanner

pytestmark = pytest.mark.integration


def _build_config(dialect: str) -> ConnectionConfig:
    ro_user = os.getenv("DEMO_RO_USER", "contextiq_ro")
    ro_password = os.environ["DEMO_RO_PASSWORD"]
    if dialect == "postgres":
        return ConnectionConfig(
            dialect="postgres",
            host=os.getenv("DEMO_PG_HOST", "localhost"),
            port=int(os.getenv("DEMO_PG_PORT", "5434")),
            database=os.getenv("DEMO_PG_DB", "demo_ecommerce"),
            username=ro_user,
            password=ro_password,
        )
    if dialect == "mysql":
        return ConnectionConfig(
            dialect="mysql",
            host=os.getenv("DEMO_MYSQL_HOST", "localhost"),
            port=int(os.getenv("DEMO_MYSQL_PORT", "3307")),
            database=os.getenv("DEMO_MYSQL_DATABASE", "core"),
            username=ro_user,
            password=ro_password,
        )
    raise ValueError(f"Unsupported test dialect: {dialect}")


@pytest.fixture(params=["postgres", "mysql"])
async def adapter(request: pytest.FixtureRequest) -> AsyncIterator[DatabaseAdapter]:
    """Yield a connected read-only adapter for PostgreSQL and MySQL."""
    dialect = str(request.param)
    config = _build_config(dialect)
    instance: DatabaseAdapter = (
        PostgresAdapter(config) if dialect == "postgres" else MySQLAdapter(config)
    )
    async with instance:
        yield instance


async def test_connect_and_test_connection(adapter: DatabaseAdapter) -> None:
    """Adapter connects as read-only user and returns version + latency."""
    result = await adapter.test_connection()
    assert result.ok is True
    assert result.dialect == adapter.dialect
    assert result.latency_ms >= 0.0
    assert result.server_version


async def test_discover_schemas_and_tables(adapter: DatabaseAdapter) -> None:
    """Both demo DBs expose raw, core, and analytics with matching tables and views."""
    schemas = {s.name for s in await adapter.discover_schemas()}
    assert {"raw", "core", "analytics"}.issubset(schemas)

    tables = await adapter.discover_tables()
    by_schema: dict[str, dict[str, str]] = {}
    for tbl in tables:
        by_schema.setdefault(tbl.schema_name, {})[tbl.name] = tbl.kind

    assert set(by_schema["raw"]) == {"raw_events", "raw_orders"}
    assert set(by_schema["core"]) == {
        "categories",
        "customers",
        "order_items",
        "orders",
        "payments",
        "products",
    }
    assert by_schema["analytics"]["dim_customers"] == "table"
    assert by_schema["analytics"]["fact_user_activity"] == "table"
    assert by_schema["analytics"]["fct_orders"] == "table"
    assert by_schema["analytics"]["monthly_active_users"] == "view"
    assert by_schema["analytics"]["daily_revenue"] == "view"
    assert by_schema["analytics"]["customer_ltv"] == "view"


async def test_column_metadata_and_comments(adapter: DatabaseAdapter) -> None:
    """Column PK, nullability, normalized types, and comments match expectations."""
    customers = await adapter.get_table_schema("core", "customers")
    cols = {c.name: c for c in customers.columns}

    assert customers.primary_keys == ["customer_id"]
    assert cols["customer_id"].is_pk is True
    assert cols["customer_id"].normalized_type == "integer"
    assert cols["email"].nullable is False
    assert cols["email"].normalized_type == "string"
    assert cols["email"].description is not None and "PII" in cols["email"].description
    assert cols["phone"].nullable is True
    assert customers.description is not None

    raw_orders = await adapter.get_table_schema("raw", "raw_orders")
    assert raw_orders.description is None


async def test_foreign_key_extraction(adapter: DatabaseAdapter) -> None:
    """Declared foreign keys in core schema are extracted accurately."""
    fks = await adapter.get_relationships(schema="core")
    edges = {(fk.source_table, fk.source_column, fk.target_table, fk.target_column) for fk in fks}
    assert {
        ("orders", "customer_id", "customers", "customer_id"),
        ("products", "category_id", "categories", "category_id"),
        ("order_items", "order_id", "orders", "order_id"),
        ("order_items", "product_id", "products", "product_id"),
        ("payments", "order_id", "orders", "order_id"),
    }.issubset(edges)
    assert all(fk.inferred is False and fk.confidence == 1.0 for fk in fks)


async def test_view_definition_retrieval(adapter: DatabaseAdapter) -> None:
    """View SQL definitions are returned for all three analytics views."""
    views = await adapter.get_view_definitions(schema="analytics")
    names = {v.name: v.definition for v in views}
    assert set(names) == {"customer_ltv", "daily_revenue", "monthly_active_users"}
    assert all(defn.strip() for defn in names.values())


async def test_execute_select_and_row_cap(adapter: DatabaseAdapter) -> None:
    """SELECT execution enforces max_rows and sets truncated flag accurately."""
    capped = await adapter.execute_query(
        "SELECT customer_id, email FROM core.customers ORDER BY customer_id",
        max_rows=5,
    )
    assert capped.columns == ["customer_id", "email"]
    assert capped.row_count == 5
    assert capped.truncated is True

    uncapped = await adapter.execute_query(
        "SELECT category_id, name FROM core.categories ORDER BY category_id",
        max_rows=50,
    )
    assert uncapped.row_count == 12
    assert uncapped.truncated is False


async def test_execute_query_statement_timeout(adapter: DatabaseAdapter) -> None:
    """Slow queries exceeding timeout_seconds fail with QueryExecutionError."""
    slow_sql = (
        "SELECT pg_sleep(2)"
        if adapter.dialect == "postgres"
        else "SELECT SUM(CRC32(CONCAT(a.event_id, b.event_id))) "
        "FROM raw.raw_events a CROSS JOIN raw.raw_events b"
    )
    with pytest.raises(QueryExecutionError):
        await adapter.execute_query(slow_sql, timeout_seconds=0.3)


@pytest.mark.parametrize(
    "write_sql",
    [
        "INSERT INTO core.categories (category_id, name, slug, description, created_at) "
        "VALUES (999, 'Hack', 'hack', 'nope', CURRENT_TIMESTAMP)",
        "DROP TABLE core.categories",
    ],
)
async def test_execute_query_rejects_writes(adapter: DatabaseAdapter, write_sql: str) -> None:
    """Write/DDL statements must be rejected by read-only enforcement on both DBs."""
    with pytest.raises(QueryExecutionError):
        await adapter.execute_query(write_sql)


async def test_full_scanner_declared_and_inferred_relationships(
    adapter: DatabaseAdapter,
) -> None:
    """SchemaScanner discovers all tables, views, declared FKs, and inferred links."""
    result = await SchemaScanner().scan(adapter=adapter)
    assert result.dialect == adapter.dialect
    assert result.warnings == []
    assert len(result.tables) == 14
    assert len(result.views) == 3

    inferred = [fk for fk in result.relationships if fk.inferred]
    assert any(
        fk.source_schema == "analytics"
        and fk.source_table == "fct_orders"
        and fk.source_column == "customer_id"
        and fk.target_schema == "core"
        and fk.target_table == "customers"
        for fk in inferred
    )
