"""Deterministic retrieval planning node deciding which sources to query per intent."""

from __future__ import annotations

import time
from typing import Any

from app.agents.nodes.common import build_trace_entry
from app.agents.state import AgentState, IntentType, RetrievalPlan


def build_plan_for_intent(intent: IntentType, has_clarification: bool) -> RetrievalPlan:
    """Return deterministic RetrievalPlan without triggering DB queries for glossary/docs."""
    if has_clarification or intent == "out_of_scope":
        return RetrievalPlan(
            use_graph=False,
            use_documents=False,
            use_live_schema=False,
            use_metadata_provider=False,
            reason="Out-of-scope or clarification required; skip retrieval.",
        )
    if intent in ("metric_definition", "documentation"):
        return RetrievalPlan(
            use_graph=True,
            use_documents=True,
            use_live_schema=False,
            use_metadata_provider=False,
            reason=f"{intent} uses CECG/governance + documents without live DB adapter calls.",
        )
    if intent == "lineage":
        return RetrievalPlan(
            use_graph=True,
            use_documents=True,
            use_live_schema=False,
            use_metadata_provider=True,
            reason="Lineage uses CECG recursive traversal (+ catalog fallback) and documents.",
        )
    if intent == "dataset_info":
        return RetrievalPlan(
            use_graph=True,
            use_documents=True,
            use_live_schema=True,
            use_metadata_provider=True,
            reason="Dataset info inspects CECG, documents, metadata catalog, and DB schema.",
        )
    return RetrievalPlan(
        use_graph=True,
        use_documents=True,
        use_live_schema=True,
        use_metadata_provider=False,
        reason="Analytics query resolves metrics, schema, and docs for SQL planning.",
    )


async def run_plan_retrieval(state: AgentState) -> dict[str, Any]:
    """Produce explicit `retrieval_plan` from classified intent."""
    started = time.perf_counter()
    intent = state.get("intent", "metric_definition")
    has_clarification = bool(state.get("clarification_question"))
    plan = build_plan_for_intent(intent, has_clarification)
    trace = [
        *list(state.get("trace") or []),
        build_trace_entry(
            "plan_retrieval",
            started,
            tool_calls=["deterministic_planner"],
            detail=(
                f"graph={plan.use_graph} docs={plan.use_documents} "
                f"schema={plan.use_live_schema} meta={plan.use_metadata_provider}"
            ),
        ),
    ]
    return {
        "retrieval_plan": plan.model_dump(mode="json"),
        "trace": trace,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
