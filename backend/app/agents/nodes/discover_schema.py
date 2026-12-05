"""Conditional live schema discovery node with per-user table access enforcement."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.agents.nodes.common import build_trace_entry
from app.agents.runtime import AgentRuntime
from app.agents.state import AgentState
from app.database.connection.models import DataSource
from app.database.discovery.scanner import SchemaScanner
from app.security.permissions import extract_user_identity, resolve_user_source_access


async def run_discover_schema(state: AgentState, runtime: AgentRuntime) -> dict[str, Any]:
    """Fetch read-only schema metadata filtered to the caller's authorized tables."""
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

    username, role, break_glass = extract_user_identity(state.get("user_context"))
    schema_items: list[dict[str, Any]] = []
    filtered_restricted = list(state.get("filtered_restricted_assets") or [])
    tool_calls: list[str] = ["db_adapter.schema", "security.rbac_filter"]
    q_lower = state["question"].lower()
    now_iso = datetime.now(UTC).isoformat()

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

            discovered_map = {
                f"{t.schema_name}.{t.table_name}".lower(): [c.name.lower() for c in t.columns]
                for t in cached_scan.tables
            }
            access = await resolve_user_source_access(
                session,
                username=username,
                role=role,
                discovered_schema=discovered_map,
                data_source_id=ds.id,
                settings=runtime.settings,
                break_glass_requested=break_glass,
            )
            for denied_tbl in access.denied_tables:
                if denied_tbl not in filtered_restricted:
                    filtered_restricted.append(denied_tbl)

            for tbl in cached_scan.tables:
                fqn = f"{tbl.schema_name}.{tbl.table_name}".lower()
                if fqn not in access.allowed_tables:
                    continue
                if tbl.table_name.lower() in q_lower or fqn in q_lower or len(schema_items) < 3:
                    allowed_col_set = set(access.allowed_tables[fqn])
                    cols = [
                        f"{c.name}:{c.normalized_type}"
                        for c in tbl.columns
                        if "*" in allowed_col_set or c.name.lower() in allowed_col_set
                    ][:12]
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
                            "provenance": {
                                "provider": f"{ds.dialect}_adapter",
                                "retrieval_path": "native",
                                "retrieved_at": now_iso,
                                "freshness": "fresh",
                            },
                        }
                    )

    trace.append(
        build_trace_entry(
            "discover_schema",
            started,
            tool_calls=tool_calls,
            detail=f"tables={len(schema_items)} filtered={len(filtered_restricted)}",
        )
    )
    return {
        "schema_context": schema_items[:8],
        "filtered_restricted_assets": filtered_restricted,
        "trace": trace,
        "errors": errors,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
