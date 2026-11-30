"""Unit tests for database models, capabilities, secrets, type normalization, and inference."""

from __future__ import annotations

import pytest

from app.database.adapters.mysql import MySQLAdapter
from app.database.adapters.postgres import PostgresAdapter
from app.database.base.capabilities import DatabaseCapabilities
from app.database.base.models import (
    ColumnInfo,
    ConnectionConfig,
    ForeignKey,
    QueryResult,
    TableSchema,
)
from app.database.base.types import normalize_vendor_type
from app.database.connection.registry import (
    AdapterRegistry,
    UnsupportedDialectError,
    create_default_registry,
)
from app.database.connection.secrets import SecretsCipher, SecretsError
from app.database.discovery.relationship_extractor import infer_relationships


def test_connection_config_hides_password_in_repr() -> None:
    """ConnectionConfig must not expose plaintext password in repr()."""
    cfg = ConnectionConfig(
        dialect="postgres",
        host="localhost",
        port=5434,
        database="demo",
        username="contextiq_ro",
        password="super-secret-password",
    )
    assert "super-secret-password" not in repr(cfg)


def test_adapter_capabilities_declared_per_vendor() -> None:
    """PostgreSQL and MySQL adapters declare distinct capability flags."""
    cfg = ConnectionConfig(
        dialect="postgres",
        host="localhost",
        port=5432,
        database="demo",
        username="ro",
        password="pw",
    )
    pg = PostgresAdapter(cfg)
    my = MySQLAdapter(cfg.model_copy(update={"dialect": "mysql", "port": 3306}))

    assert isinstance(pg.capabilities, DatabaseCapabilities)
    assert pg.dialect == "postgres"
    assert pg.capabilities.supports_schemas is True
    assert pg.capabilities.native_lineage is False

    assert my.dialect == "mysql"
    assert my.capabilities.supports_schemas is False
    assert my.capabilities.foreign_keys is True


def test_registry_register_and_lookup() -> None:
    """AdapterRegistry resolves built-in dialects and rejects unknown ones."""
    registry = create_default_registry()
    assert registry.supported_dialects() == ["mysql", "postgres"]
    assert registry.get("postgres") is PostgresAdapter
    assert registry.get("MySQL") is MySQLAdapter

    with pytest.raises(UnsupportedDialectError):
        registry.get("snowflake")

    custom = AdapterRegistry()
    custom.register("pg", PostgresAdapter)
    assert custom.is_supported("pg") is True


def test_secrets_cipher_round_trip_and_errors() -> None:
    """Fernet SecretsCipher encrypts, decrypts, and rejects tampered/empty values."""
    key = SecretsCipher.generate_key()
    cipher = SecretsCipher(key)

    ct1 = cipher.encrypt("demo-pass-123")
    ct2 = cipher.encrypt("demo-pass-123")
    assert ct1 != "demo-pass-123"
    assert ct1 != ct2  # Fernet includes random IV/timestamp
    assert cipher.decrypt(ct1) == "demo-pass-123"
    assert cipher.decrypt(ct2) == "demo-pass-123"

    other_cipher = SecretsCipher(SecretsCipher.generate_key())
    with pytest.raises(SecretsError):
        other_cipher.decrypt(ct1)

    with pytest.raises(SecretsError):
        SecretsCipher("")

    with pytest.raises(SecretsError):
        SecretsCipher("not-a-valid-fernet-key")


@pytest.mark.parametrize(
    ("dialect", "raw_type", "expected"),
    [
        ("postgres", "character varying(255)", "string"),
        ("postgres", "integer", "integer"),
        ("postgres", "bigint", "integer"),
        ("postgres", "numeric(12,2)", "decimal"),
        ("postgres", "boolean", "boolean"),
        ("postgres", "date", "date"),
        ("postgres", "timestamp with time zone", "timestamp"),
        ("postgres", "jsonb", "json"),
        ("postgres", "bytea", "binary"),
        ("postgres", "tsvector", "other"),
        ("mysql", "tinyint(1)", "boolean"),
        ("mysql", "tinyint(4)", "integer"),
        ("mysql", "int", "integer"),
        ("mysql", "decimal(10,2)", "decimal"),
        ("mysql", "datetime(6)", "timestamp"),
        ("mysql", "varchar(128)", "string"),
        ("mysql", "json", "json"),
        ("mysql", "longblob", "binary"),
    ],
)
def test_normalize_vendor_type(dialect: str, raw_type: str, expected: str) -> None:
    """Vendor data types normalize consistently to the canonical type set."""
    assert normalize_vendor_type(dialect, raw_type) == expected


def test_relationship_inference_respects_declared_fks() -> None:
    """Inferred relationships skip declared FKs and match *_id columns to PKs."""
    customers = TableSchema(
        schema_name="core",
        table_name="customers",
        kind="table",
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
    )
    orders = TableSchema(
        schema_name="core",
        table_name="orders",
        kind="table",
        columns=[
            ColumnInfo(
                name="order_id",
                data_type="integer",
                normalized_type="integer",
                nullable=False,
                is_pk=True,
                ordinal=1,
            ),
            ColumnInfo(
                name="customer_id",
                data_type="integer",
                normalized_type="integer",
                nullable=False,
                is_pk=False,
                ordinal=2,
            ),
        ],
        primary_keys=["order_id"],
        foreign_keys=[],
    )
    fct_orders = TableSchema(
        schema_name="analytics",
        table_name="fct_orders",
        kind="table",
        columns=[
            ColumnInfo(
                name="order_id",
                data_type="integer",
                normalized_type="integer",
                nullable=False,
                is_pk=True,
                ordinal=1,
            ),
            ColumnInfo(
                name="customer_id",
                data_type="integer",
                normalized_type="integer",
                nullable=False,
                is_pk=False,
                ordinal=2,
            ),
        ],
        primary_keys=["order_id"],
        foreign_keys=[],
    )

    declared = [
        ForeignKey(
            constraint_name="fk_orders_customer",
            source_schema="core",
            source_table="orders",
            source_column="customer_id",
            target_schema="core",
            target_table="customers",
            target_column="customer_id",
            inferred=False,
            confidence=1.0,
        )
    ]

    inferred = infer_relationships([customers, orders, fct_orders], declared)
    assert all(fk.inferred is True for fk in inferred)
    # Declared core.orders.customer_id is NOT duplicated as inferred
    assert not any(fk.source_schema == "core" and fk.source_table == "orders" for fk in inferred)
    # analytics.fct_orders.customer_id -> core.customers.customer_id IS inferred
    assert any(
        fk.source_schema == "analytics"
        and fk.source_table == "fct_orders"
        and fk.source_column == "customer_id"
        and fk.target_schema == "core"
        and fk.target_table == "customers"
        and fk.target_column == "customer_id"
        and fk.confidence == 0.9
        for fk in inferred
    )


def test_query_result_model() -> None:
    """QueryResult validates bounded result structure."""
    res = QueryResult(
        columns=["id"],
        rows=[{"id": 1}],
        row_count=1,
        truncated=False,
        elapsed_ms=2.5,
    )
    assert res.row_count == 1
    assert res.truncated is False
