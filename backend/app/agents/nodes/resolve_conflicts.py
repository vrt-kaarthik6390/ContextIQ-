"""Conflict detection & presentation node using Phase 5 governance rules."""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import select

from app.agents.nodes.common import build_trace_entry
from app.agents.runtime import AgentRuntime
from app.agents.state import AgentState
from app.governance.models import GovConflict


async def run_resolve_conflicts(state: AgentState, runtime: AgentRuntime) -> dict[str, Any]:
    """Check Phase 5 conflicts & competing definitions without silently choosing a single winner."""
    started = time.perf_counter()
    trace = list(state.get("trace") or [])
    meta_items = list(state.get("metadata_evidence") or [])
    doc_items = list(state.get("document_evidence") or [])
    canonical_ctx = state.get("canonical_context") or {}
    q_lower = state["question"].lower()
    primary_name = (
        str((canonical_ctx.get("primary_metric") or {}).get("name") or "").strip().lower()
    )
    scoped_to_primary = bool(primary_name and primary_name in q_lower)

    if scoped_to_primary:
        focus_items = [
            m
            for m in meta_items
            if str(m.get("title", "")).split(" [", 1)[0].strip().lower() == primary_name
        ] or meta_items
    elif state.get("intent") == "analytics_query" and not primary_name:
        focus_items = [
            m for m in meta_items if m.get("source_type") not in ("metric", "glossary_term")
        ]
    else:
        focus_items = meta_items

    matched_source_ids = {str(m.get("source_id")) for m in focus_items if m.get("source_id")}
    matched_titles_lower = {
        str(m.get("title", "")).split(" [", 1)[0].strip().lower() for m in focus_items
    }
    relevant_doc_ids = {
        str(s.get("source_id"))
        for s in (canonical_ctx.get("sources") or [])
        if s.get("source_type") == "document_chunk" and s.get("source_id")
    }

    conflicts_out: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    # 1. Inspect Phase 5 GovConflict records involving matched metrics/glossary terms
    async with runtime.session_factory() as session:
        gov_conflicts = list((await session.scalars(select(GovConflict))).all())

    for c in gov_conflicts:
        involved_ids = {
            str(v)
            for obj in (c.involved_objects or [])
            for k, v in obj.items()
            if k in ("id", "entity_id") and v
        }
        involved_names = {
            str(v).lower()
            for obj in (c.involved_objects or [])
            for k, v in obj.items()
            if k in ("name", "normalized_name") and v
        }
        relevant = bool(involved_ids & matched_source_ids) or bool(
            involved_names & matched_titles_lower
        )
        if not relevant:
            continue
        if c.conflict_type == "stale_source":
            stale_warns = list(canonical_ctx.get("security_warnings") or [])
            stale_warns.append(f"[stale_source] {c.suggested_resolution}")
            canonical_ctx["security_warnings"] = list(dict.fromkeys(stale_warns))
            continue
        is_definition_conflict = c.conflict_type in (
            "conflicting_definition",
            "cross_provider_mismatch",
            "deprecated_referenced",
        )
        if c.status == "open" or is_definition_conflict:
            seen_keys.add(c.conflict_key)
            conflicts_out.append(
                {
                    "conflict_key": c.conflict_key,
                    "conflict_type": c.conflict_type,
                    "severity": c.severity,
                    "status": c.status,
                    "suggested_resolution": c.suggested_resolution,
                    "involved_objects": c.involved_objects,
                    "evidence": c.evidence,
                }
            )

    # 2. Check multiple competing metric/glossary items retrieved together with same base name
    grouped_defs: dict[str, list[dict[str, Any]]] = {}
    for m in focus_items:
        if m.get("source_type") in ("metric", "glossary_term"):
            base_name = str(m.get("title") or "").split(" [", 1)[0].strip().lower()
            grouped_defs.setdefault(base_name, []).append(m)

    for base_name, defs in grouped_defs.items():
        has_conflict = any(base_name in str(c.get("evidence", "")) for c in conflicts_out)
        if len(defs) >= 2 and not has_conflict:
            ckey = f"retrieved_multiple:{base_name}"
            if ckey not in seen_keys:
                seen_keys.add(ckey)
                conflicts_out.append(
                    {
                        "conflict_key": ckey,
                        "conflict_type": "conflicting_definition",
                        "severity": "medium",
                        "status": "open",
                        "suggested_resolution": (
                            f"Multiple definitions exist for '{base_name}'; present all options "
                            "with their authority levels."
                        ),
                        "involved_objects": [
                            {
                                "name": d.get("title"),
                                "authority_level": d.get("authority_level"),
                                "status": d.get("governance_status"),
                                "definition": d.get("content"),
                            }
                            for d in defs
                        ],
                        "evidence": {"normalized_name": base_name},
                    }
                )

    # 3. Check outdated/conflicting documents retrieved alongside approved definitions
    for d in doc_items:
        if str(d.get("source_id") or "") not in relevant_doc_ids:
            continue
        if d.get("authority_level") == "unreliable":
            ckey = f"outdated_doc:{d.get('document_id')}"
            if ckey not in seen_keys:
                seen_keys.add(ckey)
                conflicts_out.append(
                    {
                        "conflict_key": ckey,
                        "conflict_type": "conflicting_definition",
                        "severity": "medium",
                        "status": "open",
                        "suggested_resolution": (
                            f"Outdated doc '{d.get('title')}' contradicts current approved context."
                        ),
                        "involved_objects": [
                            {
                                "name": d.get("title"),
                                "authority_level": d.get("authority_level"),
                                "section": d.get("section_path"),
                                "excerpt": str(d.get("content") or "")[:200],
                            }
                        ],
                        "evidence": {"document": d.get("title")},
                    }
                )

    trace.append(
        build_trace_entry(
            "resolve_conflicts",
            started,
            tool_calls=["governance.conflicts"],
            detail=f"conflicts={len(conflicts_out)}",
        )
    )
    return {
        "canonical_context": canonical_ctx,
        "conflicts": conflicts_out,
        "trace": trace,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
