"""Validated read-only query runner with audit logging and zero-row LLM summaries."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from decimal import Decimal
from typing import Any

import sqlglot
import structlog
from pydantic import BaseModel, Field
from sqlglot import exp

from app.database.base.adapter import DatabaseAdapter
from app.database.execution.dialects import get_dialect_profile
from app.database.execution.validator import ValidationResult, validate_sql

logger = structlog.get_logger("contextiq.sql.runner")


class ColumnSummaryStat(BaseModel):
    """Privacy-safe aggregate statistics computed locally over result columns."""

    column: str
    non_null_count: int = 0
    null_count: int = 0
    numeric_min: float | None = None
    numeric_max: float | None = None
    numeric_sum: float | None = None


class ExecutedQueryOutput(BaseModel):
    """Full client-facing query result alongside privacy-safe execution telemetry."""

    execution_id: str
    dialect: str
    sql: str
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    elapsed_ms: float = 0.0
    warnings: list[str] = Field(default_factory=list)
    summary_stats: list[ColumnSummaryStat] = Field(default_factory=list)


def compute_summary_stats(
    columns: list[str],
    rows: list[dict[str, Any]],
) -> list[ColumnSummaryStat]:
    """Compute column non-null counts and numeric min/max/sum locally (no raw values kept)."""
    stats: list[ColumnSummaryStat] = []
    for col in columns:
        non_null = 0
        nulls = 0
        nums: list[float] = []
        for row in rows:
            val = row.get(col)
            if val is None:
                nulls += 1
            else:
                non_null += 1
                if isinstance(val, bool):
                    continue
                if isinstance(val, (int, float, Decimal)):
                    nums.append(float(val))
        stats.append(
            ColumnSummaryStat(
                column=col,
                non_null_count=non_null,
                null_count=nulls,
                numeric_min=round(min(nums), 4) if nums else None,
                numeric_max=round(max(nums), 4) if nums else None,
                numeric_sum=round(sum(nums), 4) if nums else None,
            )
        )
    return stats


def summarize_result_for_llm(output: ExecutedQueryOutput | dict[str, Any]) -> str:
    """Format ONLY schema, row count, truncation flag, and numeric summary stats for LLM use.

    Guarantees zero raw database rows, cell strings, emails, or IDs ever reach the LLM prompt.
    """
    data = output.model_dump() if isinstance(output, ExecutedQueryOutput) else output
    cols = data.get("columns") or []
    row_count = int(data.get("row_count") or 0)
    truncated = bool(data.get("truncated"))
    elapsed_ms = float(data.get("elapsed_ms") or 0.0)
    stats = data.get("summary_stats") or []

    lines = [
        f"Executed SQL returned {row_count} row(s) in {elapsed_ms:.1f}ms (truncated={truncated}).",
        f"Result columns: {', '.join(cols) if cols else '(none)'}",
    ]
    stat_parts: list[str] = []
    for s in stats:
        c = s.get("column")
        if s.get("numeric_min") is not None:
            stat_parts.append(
                f"{c}[non_null={s.get('non_null_count')}, min={s.get('numeric_min')}, "
                f"max={s.get('numeric_max')}, sum={s.get('numeric_sum')}]"
            )
        else:
            stat_parts.append(f"{c}[non_null={s.get('non_null_count')}]")
    if stat_parts:
        lines.append("Aggregate statistics (no raw values): " + "; ".join(stat_parts))
    return "\n".join(lines)


async def run_validated_query(
    adapter: DatabaseAdapter,
    sql: str,
    *,
    schema_allowlist: dict[str, Iterable[str]],
    data_source_id: str | None = None,
    max_rows: int = 1000,
    timeout_seconds: float = 15.0,
    prevalidated: ValidationResult | None = None,
    denied_tables: Iterable[str] | None = None,
    blocked_pii_columns: Iterable[str] | None = None,
) -> tuple[ExecutedQueryOutput | None, ValidationResult]:
    """Validate SQL unconditionally before executing via `adapter.execute_query`."""
    validation = prevalidated
    if validation is None or not validation.ok or not validation.normalized_sql:
        validation = validate_sql(
            sql,
            dialect=adapter.dialect,
            schema_allowlist=schema_allowlist,
            max_rows=max_rows,
            denied_tables=denied_tables,
            blocked_pii_columns=blocked_pii_columns,
        )

    if not validation.ok or not validation.normalized_sql:
        return None, validation

    execution_id = str(uuid.uuid4())
    warnings = list(validation.warnings)
    exec_sql = validation.normalized_sql
    if validation.limit_applied == max_rows:
        try:
            dialect_name = get_dialect_profile(adapter.dialect).sqlglot_dialect
            probe_tree = sqlglot.parse_one(validation.normalized_sql, read=dialect_name)
            if isinstance(probe_tree, (exp.Select, exp.Union)):
                probe_tree.set("limit", exp.Limit(expression=exp.Literal.number(max_rows + 1)))
                exec_sql = probe_tree.sql(dialect=dialect_name, pretty=False)
        except Exception:
            exec_sql = validation.normalized_sql

    result = await adapter.execute_query(
        exec_sql,
        max_rows=max_rows,
        timeout_seconds=timeout_seconds,
    )
    if result.truncated:
        warnings.append(
            f"Query results truncated to max_rows={max_rows}; refine filters if needed."
        )

    stats = compute_summary_stats(result.columns, result.rows)
    output = ExecutedQueryOutput(
        execution_id=execution_id,
        dialect=adapter.dialect,
        sql=validation.normalized_sql,
        columns=result.columns,
        rows=result.rows,
        row_count=result.row_count,
        truncated=result.truncated,
        elapsed_ms=result.elapsed_ms,
        warnings=list(dict.fromkeys(warnings)),
        summary_stats=stats,
    )
    logger.info(
        "sql_query_executed",
        execution_id=execution_id,
        data_source_id=data_source_id,
        dialect=adapter.dialect,
        tables_touched=validation.tables_touched,
        row_count=output.row_count,
        truncated=output.truncated,
        elapsed_ms=output.elapsed_ms,
    )
    return output, validation
