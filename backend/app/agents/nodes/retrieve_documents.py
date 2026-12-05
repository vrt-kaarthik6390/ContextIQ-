"""Document retrieval node with ChromaDB search, sanitization, and RBAC filtering."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from app.agents.nodes.common import build_trace_entry
from app.agents.runtime import AgentRuntime
from app.agents.security import sanitize_retrieved_text
from app.agents.state import AgentState
from app.security.permissions import (
    extract_user_identity,
    resolve_table_access_for_candidates,
)


def _doc_touches_denied(doc_dict: dict[str, Any], denied_fqns: set[str]) -> str | None:
    matched = [str(e).lower() for e in (doc_dict.get("matched_entities") or [])]
    blob = " ".join(
        [
            str(doc_dict.get("title") or ""),
            str(doc_dict.get("section_path") or ""),
            str(doc_dict.get("content") or ""),
            *matched,
        ]
    ).lower()
    for d in denied_fqns:
        if d in blob:
            return d
    return None


async def run_retrieve_documents(state: AgentState, runtime: AgentRuntime) -> dict[str, Any]:
    """Query ChromaDB chunks, sanitize text, and filter documents linked to denied assets."""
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

    username, role, break_glass = extract_user_identity(state.get("user_context"))
    doc_items: list[dict[str, Any]] = []
    filtered_restricted = list(state.get("filtered_restricted_assets") or [])
    injection_flagged = False
    now_iso = datetime.now(UTC).isoformat()

    try:
        async with runtime.session_factory() as session:
            ctx = await runtime.hybrid_retriever.retrieve(session, state["question"], top_k=5)
            candidate_fqns = list(filtered_restricted)
            for doc in ctx.document_evidence:
                for ent in getattr(doc, "matched_entities", []) or []:
                    if "." in str(ent):
                        candidate_fqns.append(str(ent))
            access = await resolve_table_access_for_candidates(
                session,
                username=username,
                role=role,
                candidate_names=candidate_fqns,
                settings=runtime.settings,
                break_glass_requested=break_glass,
            )
            denied_set = {t.lower() for t in access.denied_tables}

        for doc in ctx.document_evidence:
            safe_content, flagged = sanitize_retrieved_text(doc.content)
            if flagged:
                injection_flagged = True
            item = doc.model_dump(mode="json")
            item["content"] = safe_content
            item["injection_flagged"] = flagged
            prov = dict(item.get("provenance") or {})
            prov.setdefault("retrieved_at", now_iso)
            prov.setdefault("retrieval_path", "local")
            prov.setdefault("freshness", "fresh")
            item["provenance"] = prov

            denied_hit = _doc_touches_denied(item, denied_set) if role != "admin" else None
            if denied_hit:
                if denied_hit not in filtered_restricted:
                    filtered_restricted.append(denied_hit)
                continue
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
            tool_calls=["chromadb.query", "security.sanitize", "security.rbac_filter"],
            detail=f"chunks={len(doc_items)} injection_flagged={injection_flagged}",
        )
    )
    return {
        "document_evidence": doc_items,
        "canonical_context": canonical_ctx,
        "filtered_restricted_assets": filtered_restricted,
        "trace": trace,
        "errors": errors,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
