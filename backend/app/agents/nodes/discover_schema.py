"""Conditional live schema discovery node (never called for glossary/definition intents)."""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import select

from app.agents.nodes.common import build_trace_entry
from app.agents.runtime import AgentRuntime
from app.agents.state import AgentState
from app.database.connection.models import DataSource
from app.database.discovery.scanner import SchemaScanner


async def run_discover_schema(state: AgentState, runtime: AgentRuntime) -> dict[str, Any]:
    """Fetch read-only schema metadata only when `retrieval_plan['use_live_schema']` is True."""
    started = time.perf_counter()
    plan = state.get("retrieval_plan") or {}
    trace = list(state.get("trace") or [])
    errors = list(state.get("errors") or [])

    if not plan.get("use_live_schema"):
        trace.append(build_trace_entry("discover_schema", started, status="skipped"))
        return {
            "schema_context": [],
            "trace": trace,
            "step_count": int(state.get("step_count", 0)) + 1,
        }

    schema_items: list[dict[str, Any]] = []
    tool_calls: list[str] = ["db_adapter.schema"]
    q_lower = state["question"].lower()

    async with runtime.session_factory() as session:
        sources = list(
            (await session.scalars(select(DataSource).where(DataSource.is_active.is_(True)))).all()
        )
        for ds in sources[:2]:
            cached_scan = runtime.scan_cache.get(ds.id)
            if cached_scan is None:
                runtime.db_adapter_calls += 1
                try:
                    adapter = await runtime.connection_manager.get_adapter(ds)
                    try:
                        scanner = SchemaScanner()
                        cached_scan = await scanner.scan(adapter, data_source_id=ds.id)
                        runtime.scan_cache[ds.id] = cached_scan
                    finally:
                        await adapter.close()
                except Exception as exc:
                    errors.append(f"Live schema check failed for {ds.name}: {exc}")
                    continue

            for tbl in cached_scan.tables:
                fqn = f"{tbl.schema_name}.{tbl.table_name}".lower()
                if tbl.table_name.lower() in q_lower or fqn in q_lower or len(schema_items) < 3:
                    cols = [f"{c.name}:{c.normalized_type}" for c in tbl.columns[:12]]
                    schema_items.append(
                        {
                            "source_type": "schema_table",
                            "source_id": f"{ds.id}:{fqn}",
                            "title": f"{fqn} ({ds.dialect})",
                            "section_path": f"Database ({ds.name}) > {fqn}",
                            "content": f"Table {fqn} columns: {', '.join(cols)}",
                            "authority_level": "provisional",
                            "provider": f"{ds.dialect}_adapter",
                            "columns": cols,
                            "dialect": ds.dialect,
                        }
                    )

    trace.append(
        build_trace_entry(
            "discover_schema",
            started,
            tool_calls=tool_calls,
            detail=f"tables={len(schema_items)} db_calls={runtime.db_adapter_calls}",
        )
    )
    return {
        "schema_context": schema_items[:8],
        "trace": trace,
        "errors": errors,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
