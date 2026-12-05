"""Compiled conditional LangGraph workflow with checkpointing and loop/budget guards."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from app.agents.nodes.classify_intent import run_classify_intent
from app.agents.nodes.common import make_timed_node
from app.agents.nodes.discover_schema import run_discover_schema
from app.agents.nodes.generate_response import run_generate_response
from app.agents.nodes.normalize_context import run_normalize_context
from app.agents.nodes.plan_retrieval import run_plan_retrieval
from app.agents.nodes.resolve_conflicts import run_resolve_conflicts
from app.agents.nodes.retrieve_documents import run_retrieve_documents
from app.agents.nodes.retrieve_metadata import run_retrieve_metadata
from app.agents.nodes.sql_nodes import (
    run_execute_query,
    run_generate_sql,
    run_validate_sql,
)
from app.agents.nodes.validate_evidence import run_validate_evidence
from app.agents.runtime import AgentRuntime
from app.agents.state import AgentResponse, AgentState
from app.llm.middleware import get_active_budget, question_budget_scope


def _route_after_plan(state: AgentState) -> str:
    plan = state.get("retrieval_plan") or {}
    if plan.get("use_graph"):
        return "retrieve_metadata"
    if plan.get("use_live_schema"):
        return "discover_schema"
    if plan.get("use_documents"):
        return "retrieve_documents"
    return "validate_evidence"


def _route_after_metadata(state: AgentState) -> str:
    plan = state.get("retrieval_plan") or {}
    if plan.get("use_live_schema"):
        return "discover_schema"
    if plan.get("use_documents"):
        return "retrieve_documents"
    return "normalize_context"


def _route_after_schema(state: AgentState) -> str:
    plan = state.get("retrieval_plan") or {}
    if plan.get("use_documents"):
        return "retrieve_documents"
    return "normalize_context"


def _route_after_validation(state: AgentState) -> str:
    if int(state.get("step_count", 0)) >= 24:
        return "generate_response"
    decision = state.get("decision", "answer")
    if decision == "needs_sql":
        return "generate_sql"
    return "generate_response"


def _can_retry_sql(state: AgentState, max_repairs: int) -> bool:
    if int(state.get("step_count", 0)) >= 24:
        return False
    if int(state.get("sql_attempts", 0)) > max_repairs:
        return False
    budget = get_active_budget()
    return not (budget is not None and budget.calls_used >= budget.max_calls)


def _route_after_generate_sql(state: AgentState) -> str:
    if state.get("decision") == "clarify" or state.get("sql_blocked_reason"):
        return "generate_response"
    if not state.get("sql"):
        return "generate_response"
    return "validate_sql"


def _route_after_validate_sql(state: AgentState, max_repairs: int) -> str:
    if (state.get("sql_validation") or {}).get("ok"):
        return "execute_query"
    if _can_retry_sql(state, max_repairs):
        return "generate_sql"
    return "generate_response"


def _route_after_execute_query(state: AgentState, max_repairs: int) -> str:
    if state.get("query_result") is not None:
        return "generate_response"
    if _can_retry_sql(state, max_repairs):
        return "generate_sql"
    return "generate_response"


def build_agent_graph(
    runtime: AgentRuntime,
    *,
    checkpointer: Any | None = None,
) -> Any:
    """Construct and compile ContextIQ's conditional LangGraph StateGraph."""
    timeout = runtime.node_timeout_seconds
    io_timeout = timeout * 4.0 if timeout >= 5.0 else timeout
    workflow = StateGraph(AgentState)

    workflow.add_node(
        "classify_intent",
        make_timed_node(
            "classify_intent",
            lambda s: run_classify_intent(s, runtime),
            timeout_seconds=io_timeout,
        ),
    )
    workflow.add_node(
        "plan_retrieval",
        make_timed_node("plan_retrieval", run_plan_retrieval, timeout_seconds=timeout),
    )
    workflow.add_node(
        "retrieve_metadata",
        make_timed_node(
            "retrieve_metadata",
            lambda s: run_retrieve_metadata(s, runtime),
            timeout_seconds=io_timeout,
        ),
    )
    workflow.add_node(
        "discover_schema",
        make_timed_node(
            "discover_schema",
            lambda s: run_discover_schema(s, runtime),
            timeout_seconds=timeout,
        ),
    )
    workflow.add_node(
        "retrieve_documents",
        make_timed_node(
            "retrieve_documents",
            lambda s: run_retrieve_documents(s, runtime),
            timeout_seconds=io_timeout,
        ),
    )
    workflow.add_node(
        "normalize_context",
        make_timed_node("normalize_context", run_normalize_context, timeout_seconds=timeout),
    )
    workflow.add_node(
        "resolve_conflicts",
        make_timed_node(
            "resolve_conflicts",
            lambda s: run_resolve_conflicts(s, runtime),
            timeout_seconds=timeout,
        ),
    )
    workflow.add_node(
        "validate_evidence",
        make_timed_node("validate_evidence", run_validate_evidence, timeout_seconds=timeout),
    )
    workflow.add_node(
        "generate_sql",
        make_timed_node(
            "generate_sql",
            lambda s: run_generate_sql(s, runtime),
            timeout_seconds=io_timeout,
        ),
    )
    workflow.add_node(
        "validate_sql",
        make_timed_node(
            "validate_sql",
            lambda s: run_validate_sql(s, runtime),
            timeout_seconds=timeout,
        ),
    )
    workflow.add_node(
        "execute_query",
        make_timed_node(
            "execute_query",
            lambda s: run_execute_query(s, runtime),
            timeout_seconds=io_timeout,
        ),
    )
    workflow.add_node(
        "generate_response",
        make_timed_node(
            "generate_response",
            lambda s: run_generate_response(s, runtime),
            timeout_seconds=io_timeout,
        ),
    )

    workflow.add_edge(START, "classify_intent")
    workflow.add_edge("classify_intent", "plan_retrieval")
    workflow.add_conditional_edges(
        "plan_retrieval",
        _route_after_plan,
        {
            "retrieve_metadata": "retrieve_metadata",
            "discover_schema": "discover_schema",
            "retrieve_documents": "retrieve_documents",
            "validate_evidence": "validate_evidence",
        },
    )
    workflow.add_conditional_edges(
        "retrieve_metadata",
        _route_after_metadata,
        {
            "discover_schema": "discover_schema",
            "retrieve_documents": "retrieve_documents",
            "normalize_context": "normalize_context",
        },
    )
    workflow.add_conditional_edges(
        "discover_schema",
        _route_after_schema,
        {
            "retrieve_documents": "retrieve_documents",
            "normalize_context": "normalize_context",
        },
    )
    workflow.add_edge("retrieve_documents", "normalize_context")
    workflow.add_edge("normalize_context", "resolve_conflicts")
    workflow.add_edge("resolve_conflicts", "validate_evidence")
    workflow.add_conditional_edges(
        "validate_evidence",
        _route_after_validation,
        {
            "generate_sql": "generate_sql",
            "generate_response": "generate_response",
        },
    )
    max_repairs = runtime.settings.SQL_MAX_REPAIR_ATTEMPTS
    workflow.add_conditional_edges(
        "generate_sql",
        _route_after_generate_sql,
        {
            "validate_sql": "validate_sql",
            "generate_response": "generate_response",
        },
    )
    workflow.add_conditional_edges(
        "validate_sql",
        lambda s: _route_after_validate_sql(s, max_repairs),
        {
            "execute_query": "execute_query",
            "generate_sql": "generate_sql",
            "generate_response": "generate_response",
        },
    )
    workflow.add_conditional_edges(
        "execute_query",
        lambda s: _route_after_execute_query(s, max_repairs),
        {
            "generate_response": "generate_response",
            "generate_sql": "generate_sql",
        },
    )
    workflow.add_edge("generate_response", END)

    return workflow.compile(checkpointer=checkpointer or MemorySaver())


def make_initial_state(
    *,
    question: str,
    session_id: str,
    user_context: dict[str, Any] | None = None,
) -> AgentState:
    """Build fresh per-turn initial state cleanly without leaking prior turn artifacts."""
    return {
        "question": question,
        "session_id": session_id,
        "user_context": dict(user_context or {}),
        "intent_confidence": 0.0,
        "clarification_question": None,
        "retrieval_plan": {},
        "metadata_evidence": [],
        "schema_context": [],
        "document_evidence": [],
        "canonical_context": {},
        "conflicts": [],
        "evidence_assessment": {},
        "selected_data_source": {},
        "sql_context": {},
        "sql": None,
        "sql_tables_used": [],
        "sql_assumptions": [],
        "sql_metric_used": None,
        "sql_validation": {},
        "sql_attempts": 0,
        "sql_attempt_log": [],
        "sql_repair_feedback": [],
        "sql_blocked_reason": None,
        "sql_blocked_status": None,
        "filtered_restricted_assets": [],
        "permission_denied_reason": None,
        "query_result": None,
        "response": {},
        "trace": [],
        "errors": [],
        "step_count": 0,
    }


async def invoke_agent(
    graph: Any,
    runtime: AgentRuntime,
    *,
    question: str,
    session_id: str,
    user_context: dict[str, Any] | None = None,
) -> AgentState:
    """Execute compiled LangGraph workflow under budget and recursion limits."""
    initial = make_initial_state(
        question=question, session_id=session_id, user_context=user_context
    )
    cfg = {"configurable": {"thread_id": session_id}, "recursion_limit": 35}
    with question_budget_scope(max_calls=runtime.settings.LLM_MAX_CALLS_PER_QUESTION):
        try:
            return await graph.ainvoke(initial, config=cfg)
        except Exception as exc:
            fallback = AgentResponse(
                answer=f"Agent execution degraded safely after unexpected error: {exc}",
                status="error",
                confidence=None,
                warnings=[str(exc)],
            )
            return {
                **initial,
                "intent": "out_of_scope",
                "decision": "abstain",
                "response": fallback.model_dump(mode="json"),
                "errors": [str(exc)],
            }


async def stream_agent(
    graph: Any,
    runtime: AgentRuntime,
    *,
    question: str,
    session_id: str,
    user_context: dict[str, Any] | None = None,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """Stream per-node progress events followed by final AgentState."""
    initial = make_initial_state(
        question=question, session_id=session_id, user_context=user_context
    )
    cfg = {"configurable": {"thread_id": session_id}, "recursion_limit": 35}
    merged: dict[str, Any] = dict(initial)

    with question_budget_scope(max_calls=runtime.settings.LLM_MAX_CALLS_PER_QUESTION):
        async for update in graph.astream(initial, config=cfg, stream_mode="updates"):
            if not isinstance(update, dict):
                continue
            for node_name, node_delta in update.items():
                if isinstance(node_delta, dict):
                    merged.update(node_delta)
                yield (
                    "node_complete",
                    {
                        "node": node_name,
                        "trace": (merged.get("trace") or [])[-1] if merged.get("trace") else None,
                    },
                )

    yield ("state_complete", merged)
