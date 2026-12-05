"""Property-based SQL validator fuzzing tests using Hypothesis (>=2,500 generated inputs)."""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.database.execution.validator import validate_sql

pytestmark = pytest.mark.security

ALLOWLIST = {
    "core.orders": ["order_id", "customer_id", "status", "total_amount", "ordered_at"],
    "core.customers": ["customer_id", "email", "country_code", "segment"],
    "analytics.fct_orders": ["order_id", "customer_id", "order_date", "net_revenue"],
}

WRITE_VERBS = st.sampled_from(
    [
        "DROP TABLE core.orders",
        "DELETE FROM core.orders WHERE order_id = 1",
        "UPDATE core.orders SET status = 'hacked'",
        "INSERT INTO core.orders (order_id) VALUES (999)",
        "ALTER TABLE core.orders ADD COLUMN pwn TEXT",
        "TRUNCATE TABLE core.orders",
        "CREATE TABLE core.evil (id INT)",
        "GRANT ALL ON core.orders TO public",
        "REVOKE SELECT ON core.orders FROM contextiq_ro",
        "COPY core.orders TO '/tmp/x.csv'",
        "CALL mysql.rds_kill(1)",
    ]
)

DIALECTS = st.sampled_from(["postgres", "mysql"])


@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow])
@given(dialect=DIALECTS, stmt=WRITE_VERBS, suffix=st.text(max_size=24))
def test_fuzz_write_and_ddl_verbs_never_pass(dialect: str, stmt: str, suffix: str) -> None:
    """Mutated DDL/DML statements must always be rejected."""
    res = validate_sql(f"{stmt} {suffix}", dialect=dialect, schema_allowlist=ALLOWLIST)
    assert res.ok is False


@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow])
@given(dialect=DIALECTS, payload=WRITE_VERBS)
def test_fuzz_stacked_multi_statement_never_passes(dialect: str, payload: str) -> None:
    """Stacked read + write statements must always be rejected."""
    sql = f"SELECT order_id FROM core.orders LIMIT 5; {payload}"
    res = validate_sql(sql, dialect=dialect, schema_allowlist=ALLOWLIST)
    assert res.ok is False


@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow])
@given(
    dialect=DIALECTS,
    comment_style=st.sampled_from(
        ["-- bypass", "/* hint */", "/*+ MAX_EXECUTION_TIME(1) */", "/*!50000 1 */"]
    ),
    body=st.text(alphabet=st.characters(whitelist_categories=("L", "N", "Zs")), max_size=20),
)
def test_fuzz_comments_and_hints_never_pass(
    dialect: str, comment_style: str, body: str
) -> None:
    """SQL comments and optimizer/conditional hints must always be rejected."""
    sql = f"SELECT order_id FROM core.orders {comment_style} {body} LIMIT 5"
    res = validate_sql(sql, dialect=dialect, schema_allowlist=ALLOWLIST)
    assert res.ok is False


@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow])
@given(
    dialect=DIALECTS,
    target=st.sampled_from(
        [
            "pg_catalog.pg_user",
            "information_schema.tables",
            "mysql.user",
            "secret.payroll",
            "sys.sys_config",
        ]
    ),
)
def test_fuzz_system_and_unlisted_tables_never_pass(dialect: str, target: str) -> None:
    """Queries against system schemas or unlisted tables must never validate."""
    res = validate_sql(
        f"SELECT * FROM {target} LIMIT 5",
        dialect=dialect,
        schema_allowlist=ALLOWLIST,
    )
    assert res.ok is False


@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow])
@given(dialect=DIALECTS, raw=st.text(max_size=180))
def test_fuzz_arbitrary_text_never_crashes_or_allows_unlisted(dialect: str, raw: str) -> None:
    """Arbitrary strings must never raise uncaught errors or allow non-allowlisted access."""
    res = validate_sql(raw, dialect=dialect, schema_allowlist=ALLOWLIST)
    assert isinstance(res.ok, bool)
    if res.ok:
        for tbl in res.tables_touched:
            assert tbl in ALLOWLIST
