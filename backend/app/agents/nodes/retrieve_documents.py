"""Document retrieval node with ChromaDB vector search and prompt-injection sanitization."""

from __future__ import annotations

import time
from typing import Any

from app.agents.nodes.common import build_trace_entry
from app.agents.runtime import AgentRuntime
from app.agents.security import sanitize_retrieved_text
from app.agents.state import AgentState


async def run_retrieve_documents(state: AgentState, runtime: AgentRuntime) -> dict[str, Any]:
    """Query ChromaDB chunks and sanitize text against indirect prompt injection."""
    started = time.perf_counter()
    plan = state.get("retrieval_plan") or {}
    trace = list(state.get("trace") or [])
    errors = list(state.get("errors") or [])

    if not plan.get("use_documents"):
        trace.append(build_trace_entry("retrieve_documents", started, status="skipped"))
        return {
            "document_evidence": [],
            "trace": trace,
            "step_count": int(state.get("step_count", 0)) + 1,
        }

    doc_items: list[dict[str, Any]] = []
    injection_flagged = False
    try:
        async with runtime.session_factory() as session:
            ctx = await runtime.hybrid_retriever.retrieve(session, state["question"], top_k=5)
        for doc in ctx.document_evidence:
            safe_content, flagged = sanitize_retrieved_text(doc.content)
            if flagged:
                injection_flagged = True
            item = doc.model_dump(mode="json")
            item["content"] = safe_content
            item["injection_flagged"] = flagged
            doc_items.append(item)
    except Exception as exc:
        errors.append(f"Document retrieval failed gracefully: {exc}")

    canonical_ctx = dict(state.get("canonical_context") or {})
    if injection_flagged:
        warnings = list(canonical_ctx.get("security_warnings") or [])
        warnings.append(
            "Detected and neutralized potential prompt-injection directive in retrieved "
            "document text."
        )
        canonical_ctx["security_warnings"] = warnings

    trace.append(
        build_trace_entry(
            "retrieve_documents",
            started,
            tool_calls=["chromadb.query", "security.sanitize"],
            detail=f"chunks={len(doc_items)} injection_flagged={injection_flagged}",
        )
    )
    return {
        "document_evidence": doc_items,
        "canonical_context": canonical_ctx,
        "trace": trace,
        "errors": errors,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
