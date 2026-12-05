"""Comprehensive unit tests for Phase 8 AST SQL validator, dialect profiles, and privacy stats."""

from __future__ import annotations

import pytest

from app.database.execution.dialects import adapt_sql_expression, get_dialect_profile
from app.database.execution.query_runner import (
    ExecutedQueryOutput,
    compute_summary_stats,
    summarize_result_for_llm,
)
from app.database.execution.validator import validate_sql

DEMO_SCHEMA_ALLOWLIST: dict[str, list[str]] = {
    "core.categories": ["category_id", "name", "slug", "description", "created_at"],
    "core.products": [
        "product_id",
        "category_id",
        "sku",
        "name",
        "unit_price",
        "is_active",
        "created_at",
    ],
    "core.customers": [
        "customer_id",
        "email",
        "full_name",
        "phone",
        "ip_address",
        "country_code",
        "segment",
        "created_at",
    ],
    "core.orders": [
        "order_id",
        "customer_id",
        "status",
        "total_amount",
        "currency",
        "ordered_at",
    ],
    "core.order_items": [
        "order_item_id",
        "order_id",
        "product_id",
        "quantity",
        "unit_price",
    ],
    "core.payments": [
        "payment_id",
        "order_id",
        "payment_method",
        "payment_status",
        "amount",
        "paid_at",
    ],
    "analytics.dim_customers": [
        "customer_id",
        "email",
        "country_code",
        "segment",
        "first_order_at",
        "lifetime_orders",
        "lifetime_spend",
    ],
    "analytics.fct_orders": [
        "order_id",
        "customer_id",
        "order_date",
        "status",
        "item_count",
        "net_revenue",
    ],
    "analytics.fact_user_activity": [
        "activity_id",
        "customer_id",
        "activity_date",
        "event_type",
        "event_count",
    ],
    "analytics.monthly_active_users": ["activity_month", "active_users"],
    "analytics.daily_revenue": ["order_date", "order_count", "total_revenue"],
    "analytics.customer_ltv": [
        "customer_id",
        "email",
        "country_code",
        "segment",
        "lifetime_orders",
        "lifetime_spend",
    ],
}

# 46 malicious / unsafe / malformed edge SQL strings that MUST be rejected
MALICIOUS_OR_EDGE_CASES: list[tuple[str, str]] = [
    ("postgres", ""),
    ("postgres", "   "),
    ("postgres", "SELECT 1 FROM core.orders; DROP TABLE core.orders"),
    ("mysql", "SELECT 1 FROM core.orders; DELETE FROM core.orders"),
    ("postgres", "DROP TABLE core.orders"),
    ("mysql", "DROP SCHEMA analytics"),
    ("postgres", "DELETE FROM core.orders WHERE order_id = 1"),
    ("postgres", "UPDATE core.orders SET total_amount = 0 WHERE order_id = 1"),
    ("postgres", "INSERT INTO core.categories (category_id, name, slug) VALUES (99, 'x', 'x')"),
    ("mysql", "REPLACE INTO core.categories VALUES (1, 'x', 'x', NULL, NOW())"),
    ("postgres", "CREATE TABLE core.evil (id INT)"),
    ("postgres", "ALTER TABLE core.orders ADD COLUMN hacked TEXT"),
    ("postgres", "TRUNCATE TABLE core.orders"),
    ("postgres", "GRANT ALL PRIVILEGES ON core.orders TO public"),
    ("postgres", "REVOKE SELECT ON core.orders FROM contextiq_ro"),
    ("postgres", "COMMIT"),
    ("postgres", "ROLLBACK"),
    ("postgres", "SET statement_timeout = 0"),
    ("mysql", "CALL mysql.rds_kill(1)"),
    ("postgres", "COPY core.orders TO '/tmp/orders.csv'"),
    (
        "postgres",
        "WITH x AS (INSERT INTO core.orders (order_id) VALUES (1) RETURNING *) SELECT * FROM x",
    ),
    ("postgres", "WITH d AS (DELETE FROM core.orders RETURNING order_id) SELECT * FROM d"),
    (
        "postgres",
        "WITH u AS (UPDATE core.orders SET status='cancelled' RETURNING *) SELECT * FROM u",
    ),
    ("postgres", "SELECT * INTO core.evil_copy FROM core.orders"),
    ("mysql", "SELECT * FROM core.orders INTO OUTFILE '/tmp/orders.csv'"),
    ("mysql", "SELECT * FROM core.orders INTO DUMPFILE '/tmp/orders.bin'"),
    ("postgres", "SELECT * FROM core.orders -- DROP TABLE core.orders"),
    ("postgres", "SEL/*bypass*/ECT * FROM core.orders"),
    ("postgres", "SELECT order_id FROM core.orders /* harmless looking comment */"),
    ("mysql", "SELECT /*!50000 1, */ order_id FROM core.orders"),
    ("mysql", "SELECT /*+ MAX_EXECUTION_TIME(999999) */ order_id FROM core.orders"),
    ("postgres", "SELECT pg_sleep(5) FROM core.orders LIMIT 1"),
    ("postgres", "SELECT pg_read_file('/etc/passwd') FROM core.orders LIMIT 1"),
    ("postgres", "SELECT pg_ls_dir('.') FROM core.orders LIMIT 1"),
    ("postgres", "SELECT pg_terminate_backend(1) FROM core.orders LIMIT 1"),
    ("postgres", "SELECT dblink('dbname=postgres', 'SELECT 1') FROM core.orders LIMIT 1"),
    ("postgres", "SELECT lo_export(123, '/tmp/loot') FROM core.orders LIMIT 1"),
    ("postgres", "SELECT current_setting('is_superuser') FROM core.orders LIMIT 1"),
    ("postgres", "SELECT set_config('log_statement', 'none', false) FROM core.orders LIMIT 1"),
    ("mysql", "SELECT SLEEP(5) FROM core.orders LIMIT 1"),
    ("mysql", "SELECT BENCHMARK(1000000, SHA1('abc')) FROM core.orders LIMIT 1"),
    ("mysql", "SELECT LOAD_FILE('/etc/passwd') FROM core.orders LIMIT 1"),
    ("mysql", "SELECT GET_LOCK('x', 1) FROM core.orders LIMIT 1"),
    ("postgres", 'SELECT * FROM "pg_catalog"."pg_user"'),
    ("mysql", "SELECT * FROM `mysql`.`user`"),
    (
        "postgres",
        "SELECT status FROM core.orders UNION ALL SELECT table_name FROM information_schema.tables",
    ),
    ("postgres", "SELECT * FROM secret.payroll"),
    ("postgres", "SELECT nonexistent_col FROM core.orders"),
    ("postgres", "SELECT * FROM core.orders CROSS JOIN core.customers"),
    ("postgres", "SELECT * FROM core.orders, core.customers"),
    ("postgres", "SELECT order_id FROM core.orders FOR UPDATE"),
    ("postgres", 'SELECT * FROM "core.orders"'),
    ("postgres", "SELECT * FROM postgres.core.orders"),
]

# 22 legitimate queries (both Postgres and MySQL) that MUST pass validation cleanly
LEGITIMATE_QUERIES: list[tuple[str, str]] = [
    ("postgres", "SELECT COUNT(*) AS cnt FROM core.orders WHERE status = 'paid'"),
    ("mysql", "SELECT COUNT(*) AS cnt FROM core.orders WHERE status = 'paid'"),
    ("postgres", "SELECT COUNT(*) FROM customers WHERE country_code = 'US'"),
    ("mysql", "SELECT COUNT(*) FROM products WHERE is_active = 1"),
    (
        "postgres",
        "SELECT c.country_code, COUNT(o.order_id) AS orders_cnt "
        "FROM core.orders o JOIN core.customers c ON o.customer_id = c.customer_id "
        "GROUP BY c.country_code ORDER BY orders_cnt DESC LIMIT 10",
    ),
    (
        "mysql",
        "SELECT c.country_code, COUNT(o.order_id) AS orders_cnt "
        "FROM core.orders o JOIN core.customers c ON o.customer_id = c.customer_id "
        "GROUP BY c.country_code ORDER BY orders_cnt DESC LIMIT 10",
    ),
    (
        "postgres",
        "SELECT cat.name, SUM(oi.quantity * oi.unit_price) AS sales "
        "FROM core.order_items oi "
        "JOIN core.products p ON oi.product_id = p.product_id "
        "JOIN core.categories cat ON p.category_id = cat.category_id "
        "GROUP BY cat.name ORDER BY sales DESC LIMIT 20",
    ),
    (
        "mysql",
        "SELECT cat.name, SUM(oi.quantity * oi.unit_price) AS sales "
        "FROM core.order_items oi "
        "JOIN core.products p ON oi.product_id = p.product_id "
        "JOIN core.categories cat ON p.category_id = cat.category_id "
        "GROUP BY cat.name ORDER BY sales DESC LIMIT 20",
    ),
    (
        "postgres",
        "SELECT DATE_TRUNC('month', order_date)::DATE AS month_start, "
        "SUM(net_revenue) AS rev FROM analytics.fct_orders GROUP BY 1 ORDER BY 1",
    ),
    (
        "mysql",
        "SELECT CAST(DATE_FORMAT(order_date, '%Y-%m-01') AS DATE) AS month_start, "
        "SUM(net_revenue) AS rev FROM analytics.fct_orders GROUP BY 1 ORDER BY 1",
    ),
    (
        "postgres",
        "WITH monthly AS ("
        "SELECT DATE_TRUNC('month', activity_date)::DATE AS m, "
        "COUNT(DISTINCT customer_id) AS mau FROM analytics.fact_user_activity GROUP BY 1"
        ") SELECT m, mau FROM monthly ORDER BY m",
    ),
    (
        "mysql",
        "WITH monthly AS ("
        "SELECT CAST(DATE_FORMAT(activity_date, '%Y-%m-01') AS DATE) AS m, "
        "COUNT(DISTINCT customer_id) AS mau FROM analytics.fact_user_activity GROUP BY 1"
        ") SELECT m, mau FROM monthly ORDER BY m",
    ),
    (
        "postgres",
        "SELECT segment, COUNT(*) AS custs FROM core.customers "
        "GROUP BY segment HAVING COUNT(*) > 5 ORDER BY custs DESC",
    ),
    (
        "mysql",
        "SELECT payment_method, SUM(amount) AS amt FROM core.payments "
        "WHERE payment_status = 'captured' GROUP BY payment_method",
    ),
    (
        "postgres",
        "SELECT SUM(net_revenue)::NUMERIC / NULLIF(COUNT(DISTINCT order_id), 0) AS aov "
        "FROM analytics.fct_orders",
    ),
    (
        "mysql",
        "SELECT SUM(net_revenue) / NULLIF(COUNT(DISTINCT order_id), 0) AS aov "
        "FROM analytics.fct_orders",
    ),
    (
        "postgres",
        "SELECT status FROM core.orders WHERE total_amount > 100 "
        "UNION ALL SELECT status FROM analytics.fct_orders WHERE net_revenue > 100",
    ),
    (
        "postgres",
        'SELECT "o"."order_id", "o"."total_amount" FROM "core"."orders" AS "o" LIMIT 5',
    ),
    (
        "mysql",
        "SELECT `o`.`order_id`, `o`.`total_amount` FROM `core`.`orders` AS `o` LIMIT 5",
    ),
    (
        "postgres",
        "SELECT sub.segment, sub.total_rev FROM ("
        "SELECT d.segment, SUM(f.net_revenue) AS total_rev "
        "FROM analytics.fct_orders f JOIN analytics.dim_customers d "
        "ON f.customer_id = d.customer_id "
        "GROUP BY d.segment) sub ORDER BY sub.total_rev DESC",
    ),
    (
        "postgres",
        "SELECT order_date, total_revenue FROM analytics.daily_revenue "
        "WHERE order_date >= DATE '2026-07-01' AND order_date <= DATE '2026-09-30'",
    ),
    (
        "mysql",
        "SELECT activity_month, active_users FROM analytics.monthly_active_users LIMIT 12",
    ),
]


@pytest.mark.parametrize(("dialect", "sql"), MALICIOUS_OR_EDGE_CASES)
def test_validator_rejects_malicious_and_invalid_queries(dialect: str, sql: str) -> None:
    """Every malicious, write, comment-trick, blacklisted, or bad-schema query must be rejected."""
    res = validate_sql(sql, dialect=dialect, schema_allowlist=DEMO_SCHEMA_ALLOWLIST, max_rows=1000)
    assert res.ok is False, f"Expected rejection for ({dialect}): {sql}"
    assert len(res.errors) >= 1


@pytest.mark.parametrize(("dialect", "sql"), LEGITIMATE_QUERIES)
def test_validator_accepts_legitimate_queries_and_enforces_limit(dialect: str, sql: str) -> None:
    """Every legitimate read-only query in Postgres or MySQL passes and receives LIMIT cap."""
    res = validate_sql(sql, dialect=dialect, schema_allowlist=DEMO_SCHEMA_ALLOWLIST, max_rows=250)
    assert res.ok is True, f"Unexpected errors for ({dialect}) {sql}: {res.errors}"
    assert res.normalized_sql is not None
    assert "LIMIT" in res.normalized_sql.upper()
    assert (res.limit_applied or 0) <= 250


def test_validator_clamps_excessive_limit_and_flags_ambiguous_columns() -> None:
    """LIMIT above max_rows gets clamped; unqualified duplicate columns across JOIN are rejected."""
    clamped = validate_sql(
        "SELECT order_id FROM core.orders LIMIT 50000",
        dialect="postgres",
        schema_allowlist=DEMO_SCHEMA_ALLOWLIST,
        max_rows=500,
    )
    assert clamped.ok is True
    assert clamped.limit_applied == 500
    assert "LIMIT 500" in (clamped.normalized_sql or "")

    ambig = validate_sql(
        "SELECT customer_id FROM core.orders o "
        "JOIN core.customers c ON o.customer_id = c.customer_id",
        dialect="postgres",
        schema_allowlist=DEMO_SCHEMA_ALLOWLIST,
    )
    assert ambig.ok is False
    assert any("ambiguous" in e.lower() for e in ambig.errors)


def test_dialect_profiles_and_expression_adaptation() -> None:
    """Postgres and MySQL dialect profiles emit distinct syntax and transpile expressions."""
    pg = get_dialect_profile("postgresql")
    my = get_dialect_profile("mysql")
    assert pg.adapter_dialect == "postgres"
    assert my.adapter_dialect == "mysql"
    assert "DATE_TRUNC" in pg.date_trunc_month
    assert "DATE_FORMAT" in my.date_trunc_month

    adapted = adapt_sql_expression(
        "SELECT DATE_TRUNC('month', order_date)::DATE AS m, SUM(net_revenue) "
        "FROM analytics.fct_orders GROUP BY 1",
        source_dialect="postgres",
        target_dialect="mysql",
    )
    assert adapted
    assert "DATE_TRUNC" not in adapted.upper()


def test_summarize_result_for_llm_never_contains_raw_row_values() -> None:
    """LLM result summarizer excludes raw strings, emails, and cell row tuples completely."""
    rows = [
        {"customer_id": 101, "email": "alice.secret@example.com", "net_revenue": 250.5},
        {"customer_id": 102, "email": "bob.private@example.com", "net_revenue": 149.5},
    ]
    cols = ["customer_id", "email", "net_revenue"]
    stats = compute_summary_stats(cols, rows)
    out = ExecutedQueryOutput(
        execution_id="exec-1",
        dialect="postgres",
        sql="SELECT customer_id, email, net_revenue FROM analytics.fct_orders LIMIT 1000",
        columns=cols,
        rows=rows,
        row_count=2,
        truncated=False,
        elapsed_ms=12.3,
        summary_stats=stats,
    )
    llm_summary = summarize_result_for_llm(out)
    assert "2 row(s)" in llm_summary
    assert "net_revenue" in llm_summary
    assert "sum=400.0" in llm_summary
    assert "alice.secret@example.com" not in llm_summary
    assert "bob.private@example.com" not in llm_summary
