"""Phase 8 SQL generation, validation, and execution stub nodes."""

from __future__ import annotations

import time
from typing import Any

from app.agents.nodes.common import build_trace_entry
from app.agents.state import AgentState


async def run_generate_sql_stub(state: AgentState) -> dict[str, Any]:
    """Placeholder node returning Phase 8 SQL generation stub."""
    started = time.perf_counter()
    trace = [
        *list(state.get("trace") or []),
        build_trace_entry(
            "generate_sql",
            started,
            status="stub",
            detail="SQL generation not implemented yet (scheduled for Phase 8).",
        ),
    ]
    return {
        "sql": "-- NOT IMPLEMENTED YET (Phase 8 SQL Generation Engine)",
        "trace": trace,
        "step_count": int(state.get("step_count", 0)) + 1,
    }


async def run_validate_sql_stub(state: AgentState) -> dict[str, Any]:
    """Placeholder node returning Phase 8 SQLGlot validation stub."""
    started = time.perf_counter()
    trace = [
        *list(state.get("trace") or []),
        build_trace_entry(
            "validate_sql",
            started,
            status="stub",
            detail="SQL validation not implemented yet (scheduled for Phase 8).",
        ),
    ]
    return {
        "trace": trace,
        "step_count": int(state.get("step_count", 0)) + 1,
    }


async def run_execute_query_stub(state: AgentState) -> dict[str, Any]:
    """Placeholder node returning Phase 8 read-only SQL execution stub."""
    started = time.perf_counter()
    trace = [
        *list(state.get("trace") or []),
        build_trace_entry(
            "execute_query",
            started,
            status="stub",
            detail="Query execution not implemented yet (scheduled for Phase 8).",
        ),
    ]
    return {
        "query_result": {
            "status": "not_implemented",
            "message": "Read-only SQL generation and execution will be implemented in Phase 8.",
        },
        "trace": trace,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
