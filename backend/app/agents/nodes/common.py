"""Shared trace recording and timeout utilities for LangGraph nodes."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from app.agents.state import AgentState, TraceStep


def build_trace_entry(
    node_name: str,
    started_at: float,
    *,
    status: str = "ok",
    tool_calls: list[str] | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    """Create a serialized TraceStep dictionary."""
    elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 2)
    step = TraceStep(
        node=node_name,
        status=status,  # type: ignore[arg-type]
        elapsed_ms=elapsed_ms,
        tool_calls=tool_calls or [],
        detail=detail,
    )
    return step.model_dump(mode="json")


async def run_with_timeout(
    coro: Awaitable[dict[str, Any]],
    *,
    node_name: str,
    state: AgentState,
    timeout_seconds: float,
) -> dict[str, Any]:
    """Execute a node coroutine with timeout protection, degrading cleanly on timeout."""
    started = time.perf_counter()
    try:
        return await asyncio.wait_for(coro, timeout=timeout_seconds)
    except TimeoutError:
        errors = [
            *list(state.get("errors") or []),
            f"Node '{node_name}' timed out after {timeout_seconds}s.",
        ]
        trace = [
            *list(state.get("trace") or []),
            build_trace_entry(
                node_name,
                started,
                status="error",
                detail="timeout",
            ),
        ]
        return {"errors": errors, "trace": trace, "step_count": int(state.get("step_count", 0)) + 1}


def make_timed_node(
    node_name: str,
    fn: Callable[[AgentState], Awaitable[dict[str, Any]]],
    *,
    timeout_seconds: float = 15.0,
) -> Callable[[AgentState], Awaitable[dict[str, Any]]]:
    """Wrap a node coroutine with per-node timeout protection and loop counter bump."""

    async def _wrapped(state: AgentState) -> dict[str, Any]:
        return await run_with_timeout(
            fn(state),
            node_name=node_name,
            state=state,
            timeout_seconds=timeout_seconds,
        )

    return _wrapped
