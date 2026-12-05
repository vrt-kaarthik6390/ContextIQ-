"""SQL dialect profiles and SQLGlot expression transpilation utilities."""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot.errors import SqlglotError


@dataclass(frozen=True)
class DialectProfile:
    """Dialect-specific quoting, syntax, date expression, and safety rules."""

    adapter_dialect: str
    sqlglot_dialect: str
    display_name: str
    quote_char: str
    date_trunc_month: str
    date_trunc_day: str
    date_lookback_days: str
    integer_division_rule: str
    schema_qualification_rule: str
    limit_syntax: str
    forbidden_functions: frozenset[str]
    forbidden_schemas: frozenset[str]

    def to_prompt_instructions(self) -> str:
        """Render concise dialect guidance for SQL generation prompts."""
        return (
            f"Target SQL Dialect: {self.display_name} (SQLGlot dialect='{self.sqlglot_dialect}')\n"
            f"- Identifier quoting: {self.quote_char}identifier{self.quote_char} "
            "(prefer unquoted lowercase identifiers when valid).\n"
            f"- Schema qualification: {self.schema_qualification_rule}\n"
            f"- Monthly bucketing: {self.date_trunc_month}\n"
            f"- Daily bucketing: {self.date_trunc_day}\n"
            f"- Rolling day filter example: {self.date_lookback_days}\n"
            f"- Division rule: {self.integer_division_rule}\n"
            f"- Row limit syntax: {self.limit_syntax}"
        )


_SHARED_FORBIDDEN_SCHEMAS = frozenset(
    {
        "pg_catalog",
        "pg_toast",
        "information_schema",
        "mysql",
        "performance_schema",
        "sys",
        "ndbinfo",
    }
)

_POSTGRES_PROFILE = DialectProfile(
    adapter_dialect="postgres",
    sqlglot_dialect="postgres",
    display_name="PostgreSQL 16",
    quote_char='"',
    date_trunc_month="DATE_TRUNC('month', <date_col>)::DATE",
    date_trunc_day="DATE_TRUNC('day', <date_col>)::DATE",
    date_lookback_days="<ts_col> >= CURRENT_DATE - INTERVAL '90 days'",
    integer_division_rule=(
        "Cast numerator or multiply by 1.0 before dividing integers "
        "(e.g. SUM(x)::NUMERIC / NULLIF(COUNT(*), 0))."
    ),
    schema_qualification_rule=(
        "Always qualify every table as schema.table (e.g., core.orders, analytics.fct_orders)."
    ),
    limit_syntax="Use trailing `LIMIT N` (no TOP or FETCH FIRST required).",
    forbidden_functions=frozenset(
        {
            "pg_sleep",
            "pg_read_file",
            "pg_read_binary_file",
            "pg_ls_dir",
            "pg_stat_file",
            "pg_stat_activity",
            "pg_terminate_backend",
            "pg_cancel_backend",
            "pg_reload_conf",
            "pg_rotate_logfile",
            "lo_import",
            "lo_export",
            "lo_get",
            "lo_put",
            "dblink",
            "dblink_exec",
            "dblink_connect",
            "query_to_xml",
            "current_setting",
            "set_config",
            "inet_server_addr",
            "inet_client_addr",
            "sleep",
            "benchmark",
            "load_file",
        }
    ),
    forbidden_schemas=_SHARED_FORBIDDEN_SCHEMAS,
)

_MYSQL_PROFILE = DialectProfile(
    adapter_dialect="mysql",
    sqlglot_dialect="mysql",
    display_name="MySQL 8.4",
    quote_char="`",
    date_trunc_month="CAST(DATE_FORMAT(<date_col>, '%Y-%m-01') AS DATE)",
    date_trunc_day="DATE(<date_col>)",
    date_lookback_days="<ts_col> >= DATE_SUB(CURDATE(), INTERVAL 90 DAY)",
    integer_division_rule=(
        "Always guard denominators with `NULLIF(..., 0)` (MySQL `/` returns floating/decimal)."
    ),
    schema_qualification_rule=(
        "Always qualify every table as schema.table (e.g., core.orders, analytics.fct_orders)."
    ),
    limit_syntax="Use trailing `LIMIT N`.",
    forbidden_functions=frozenset(
        {
            "sleep",
            "benchmark",
            "load_file",
            "sys_exec",
            "sys_eval",
            "get_lock",
            "release_lock",
            "is_free_lock",
            "is_used_lock",
            "wait_for_executed_gtid_set",
            "master_pos_wait",
            "pg_sleep",
            "pg_read_file",
            "dblink",
            "dblink_exec",
        }
    ),
    forbidden_schemas=_SHARED_FORBIDDEN_SCHEMAS,
)


def normalize_dialect_name(dialect: str) -> str:
    """Normalize vendor aliases (`postgresql`, `pg`, `mysql`) to canonical adapter dialect."""
    cleaned = dialect.strip().lower()
    if cleaned in ("postgres", "postgresql", "pg"):
        return "postgres"
    if cleaned in ("mysql", "mysql8"):
        return "mysql"
    raise ValueError(f"Unsupported SQL dialect: '{dialect}'")


def get_dialect_profile(dialect: str) -> DialectProfile:
    """Return DialectProfile for the given adapter or SQLGlot dialect string."""
    canon = normalize_dialect_name(dialect)
    if canon == "postgres":
        return _POSTGRES_PROFILE
    return _MYSQL_PROFILE


def adapt_sql_expression(
    sql_expr: str,
    *,
    source_dialect: str | None,
    target_dialect: str,
) -> str:
    """Transpile a SQL snippet to the target dialect via SQLGlot when safe."""
    cleaned = (sql_expr or "").strip()
    if not cleaned:
        return ""
    src = normalize_dialect_name(source_dialect) if source_dialect else "postgres"
    dst = normalize_dialect_name(target_dialect)
    if src == dst:
        return cleaned
    try:
        transpiled = sqlglot.transpile(
            cleaned,
            read=get_dialect_profile(src).sqlglot_dialect,
            write=get_dialect_profile(dst).sqlglot_dialect,
        )
        return transpiled[0] if transpiled else cleaned
    except SqlglotError:
        return cleaned
