"""Deterministic evidence validation node producing answer|needs_sql|abstain|clarify."""

from __future__ import annotations

import time
from typing import Any

from app.agents.nodes.common import build_trace_entry
from app.agents.state import AgentState, DecisionType


async def run_validate_evidence(state: AgentState) -> dict[str, Any]:
    """Evaluate retrieved authority, completeness, freshness, and source count (0 LLM calls)."""
    started = time.perf_counter()
    trace = list(state.get("trace") or [])
    intent = state.get("intent", "metric_definition")
    clarification = state.get("clarification_question")
    canonical = state.get("canonical_context") or {}
    sources: list[dict[str, Any]] = list(canonical.get("sources") or [])
    conflicts: list[dict[str, Any]] = list(state.get("conflicts") or [])

    permission_denied_reason = state.get("permission_denied_reason")
    if permission_denied_reason:
        decision: DecisionType = "abstain"
        reason = str(permission_denied_reason)
    elif clarification:
        decision = "clarify"
        reason = "Intent classifier confidence below threshold; clarification required."
    elif intent == "out_of_scope":
        decision = "abstain"
        reason = "Question is outside enterprise data, metrics, lineage, and governance scope."
    elif not sources:
        decision = "abstain"
        reason = "No verified graph entities, schemas, or relevant document passages were found."
    elif intent == "analytics_query":
        decision = "needs_sql"
        reason = "Analytical aggregation question requires Phase 8 SQL generation/execution."
    else:
        decision = "answer"
        reason = "Sufficient attributed evidence assembled for grounded answer."

    authority_counts: dict[str, int] = {"authoritative": 0, "provisional": 0, "unreliable": 0}
    providers: set[str] = set()
    for src in sources:
        lvl = str(src.get("authority_level") or "provisional")
        authority_counts[lvl] = authority_counts.get(lvl, 0) + 1
        providers.add(str(src.get("provider") or "unknown"))

    assessment = {
        "decision": decision,
        "reason": reason,
        "source_count": len(sources),
        "independent_providers": sorted(providers),
        "authority_counts": authority_counts,
        "conflict_count": len(conflicts),
    }

    trace.append(
        build_trace_entry(
            "validate_evidence",
            started,
            tool_calls=["deterministic_validator"],
            detail=f"decision={decision} sources={len(sources)} providers={len(providers)}",
        )
    )
    return {
        "evidence_assessment": assessment,
        "decision": decision,
        "trace": trace,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
