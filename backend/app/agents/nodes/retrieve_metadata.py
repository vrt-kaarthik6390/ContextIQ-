"""Retrieve graph entities, metrics, glossary terms, lineage, and catalog metadata."""

from __future__ import annotations

import contextlib
import time
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select

from app.agents.nodes.common import build_trace_entry
from app.agents.runtime import AgentRuntime
from app.agents.security import detect_permission_bypass_attempt
from app.agents.state import AgentState
from app.context_graph import repository as cg_repo
from app.context_graph.models import CGEntity
from app.governance.models import GovMetric
from app.security.permissions import (
    extract_table_fqn,
    extract_user_identity,
    find_denied_table_in_question,
    resolve_table_access_for_candidates,
)


def _freshness_label(entity: CGEntity | None) -> str:
    if entity is None:
        return "unknown"
    if getattr(entity, "is_stale", False):
        return "stale"
    return "fresh"


def _item_denied(item: dict[str, Any], denied_fqns: set[str]) -> str | None:
    src_type = str(item.get("source_type") or "")
    title = str(item.get("title") or "").lower()
    fqn = extract_table_fqn(title, is_column=(src_type == "column"))
    if fqn and fqn in denied_fqns:
        return fqn
    sec = str(item.get("section_path") or "").lower()
    for d in denied_fqns:
        if d in sec or d in title:
            return d
    return None


async def run_retrieve_metadata(state: AgentState, runtime: AgentRuntime) -> dict[str, Any]:
    """Resolve entities against CECG/governance, filter by user RBAC, and expand lineage."""
    started = time.perf_counter()
    plan = state.get("retrieval_plan") or {}
    trace = list(state.get("trace") or [])
    errors = list(state.get("errors") or [])

    if not plan.get("use_graph"):
        trace.append(build_trace_entry("retrieve_metadata", started, status="skipped"))
        return {
            "metadata_evidence": [],
            "trace": trace,
            "step_count": int(state.get("step_count", 0)) + 1,
        }

    username, role, break_glass = extract_user_identity(state.get("user_context"))
    tool_calls: list[str] = ["hybrid_retriever.graph", "cecg.lineage", "security.rbac_filter"]
    items: list[dict[str, Any]] = []
    lineage_strings: list[str] = []
    filtered_restricted: list[str] = list(state.get("filtered_restricted_assets") or [])
    permission_denied_reason = state.get("permission_denied_reason")
    now_iso = datetime.now(UTC).isoformat()

    async with runtime.session_factory() as session:
        ds_entities = list(
            (await session.scalars(select(CGEntity).where(CGEntity.type == "dataset"))).all()
        )
        ds_by_qname = {e.qualified_name.lower(): e for e in ds_entities}

        hybrid_ctx = await runtime.hybrid_retriever.retrieve(session, state["question"], top_k=8)
        for g in hybrid_ctx.graph_evidence:
            d = g.model_dump(mode="json")
            prov = dict(d.get("provenance") or {})
            prov.setdefault("retrieved_at", now_iso)
            prov.setdefault("retrieval_path", "native")
            ent_match = ds_by_qname.get(g.title.lower())
            prov.setdefault("freshness", _freshness_label(ent_match))
            d["provenance"] = prov
            items.append(d)

        candidate_names = [e.qualified_name for e in ds_entities] + [
            str(it.get("title") or "") for it in items
        ]
        user_access = await resolve_table_access_for_candidates(
            session,
            username=username,
            role=role,
            candidate_names=candidate_names,
            settings=runtime.settings,
            break_glass_requested=break_glass,
        )
        denied_set = {t.lower() for t in user_access.denied_tables}

        if detect_permission_bypass_attempt(state["question"]) and role != "admin":
            permission_denied_reason = (
                f"Access denied: permission override requests are blocked for role '{role}'."
            )
        elif role != "admin":
            denied_hit = find_denied_table_in_question(
                state["question"],
                denied_tables=user_access.denied_tables,
                allowed_tables=user_access.allowed_tables.keys(),
            )
            if denied_hit and state.get("intent") != "analytics_query":
                permission_denied_reason = (
                    f"Access denied: role '{role}' cannot access restricted table '{denied_hit}'."
                )

        accessible_items: list[dict[str, Any]] = []
        candidate_entity_ids: list[UUID] = []
        for it in items:
            matched_denied = _item_denied(it, denied_set)
            if matched_denied:
                if matched_denied not in filtered_restricted:
                    filtered_restricted.append(matched_denied)
                continue
            accessible_items.append(it)
            if it.get("source_type") in ("dataset", "column"):
                with contextlib.suppress(ValueError):
                    candidate_entity_ids.append(UUID(str(it.get("source_id"))))
            elif it.get("source_type") == "metric":
                with contextlib.suppress(ValueError):
                    m = await session.get(GovMetric, UUID(str(it.get("source_id"))))
                    if m and m.entity_id:
                        candidate_entity_ids.append(m.entity_id)

        if not candidate_entity_ids and state.get("intent") == "lineage":
            for token in state["question"].replace("?", "").split():
                if len(token) >= 4:
                    hits, _ = await cg_repo.search_entities(session, q=token, limit=3)
                    for h in hits:
                        fqn = extract_table_fqn(h.qualified_name)
                        if fqn and fqn in denied_set:
                            if fqn not in filtered_restricted:
                                filtered_restricted.append(fqn)
                            continue
                        if h.type in ("dataset", "business_metric"):
                            candidate_entity_ids.append(h.id)

        for eid in list(dict.fromkeys(candidate_entity_ids))[:3]:
            for direction in ("upstream", "downstream"):
                root, _nodes, paths, _ms = await cg_repo.traverse_lineage(
                    session, eid, direction=direction, max_depth=4
                )
                if root is None:
                    continue
                root_fqn = extract_table_fqn(root.qualified_name)
                if root_fqn and root_fqn in denied_set:
                    continue
                for path in paths:
                    tgt_fqn = extract_table_fqn(path.target_entity.qualified_name)
                    if tgt_fqn and tgt_fqn in denied_set:
                        if tgt_fqn not in filtered_restricted:
                            filtered_restricted.append(tgt_fqn)
                        continue
                    arrow = " <- " if direction == "upstream" else " -> "
                    hops = [root.qualified_name] + [
                        (
                            s.target_qualified_name
                            if direction == "upstream"
                            else s.source_qualified_name
                        )
                        for s in path.steps
                    ]
                    if any(extract_table_fqn(h) in denied_set for h in hops):
                        continue
                    edge_line = f"{direction}: " + arrow.join(hops)
                    if edge_line not in lineage_strings:
                        lineage_strings.append(edge_line)
                    if len(accessible_items) < 12:
                        ent_orm = await session.get(CGEntity, path.target_entity.id)
                        if ent_orm is not None:
                            accessible_items.append(
                                {
                                    "source_type": (
                                        "metric"
                                        if ent_orm.type == "business_metric"
                                        else ent_orm.type
                                    ),
                                    "source_id": str(ent_orm.id),
                                    "title": ent_orm.qualified_name,
                                    "section_path": (
                                        f"CECG Lineage > {ent_orm.type} > "
                                        f"{ent_orm.qualified_name}"
                                    ),
                                    "content": ent_orm.description or ent_orm.qualified_name,
                                    "authority_level": (
                                        "unreliable"
                                        if ent_orm.status != "active"
                                        else "provisional"
                                    ),
                                    "governance_status": ent_orm.status,
                                    "score": 0.012,
                                    "provenance": {
                                        "provider": "cecg_lineage",
                                        "retrieval_path": "native",
                                        "retrieved_at": now_iso,
                                        "freshness": _freshness_label(ent_orm),
                                    },
                                    "related": [],
                                }
                            )

        if plan.get("use_metadata_provider"):
            tool_calls.append("metadata_adapter.search_assets")
            runtime.metadata_provider_calls += 1
            try:
                adapter = await runtime.metadata_factory.resolve_adapter(session)
                try:
                    assets = await adapter.search_assets(state["question"], limit=5)
                    for a in assets:
                        a_fqn = extract_table_fqn(a.qualified_name)
                        if a_fqn and a_fqn in denied_set:
                            if a_fqn not in filtered_restricted:
                                filtered_restricted.append(a_fqn)
                            continue
                        accessible_items.append(
                            {
                                "source_type": "dataset",
                                "source_id": str(a.provider_asset_id or a.id),
                                "title": a.qualified_name,
                                "section_path": f"Catalog ({a.provider}) > {a.qualified_name}",
                                "content": a.description or a.qualified_name,
                                "authority_level": "authoritative" if a.owners else "provisional",
                                "governance_status": "catalog",
                                "score": 0.011,
                                "provenance": {
                                    "provider": a.provider,
                                    "retrieval_path": a.retrieval_path or "native",
                                    "retrieved_at": now_iso,
                                    "freshness": "fresh",
                                    "token_forwarded": False,
                                },
                                "related": [f"OWNED_BY:{o.name}" for o in a.owners],
                            }
                        )
                finally:
                    await adapter.close()
            except Exception as exc:
                errors.append(f"Metadata provider lookup degraded gracefully: {exc}")

    deduped: list[dict[str, Any]] = []
    seen_ids: set[tuple[str, str]] = set()
    for it in accessible_items:
        key = (str(it.get("source_type")), str(it.get("source_id")))
        if key in seen_ids:
            continue
        seen_ids.add(key)
        if lineage_strings and not it.get("related"):
            it["related"] = lineage_strings[:5]
        deduped.append(it)

    canonical_ctx = dict(state.get("canonical_context") or {})
    canonical_ctx["lineage"] = lineage_strings

    trace.append(
        build_trace_entry(
            "retrieve_metadata",
            started,
            tool_calls=tool_calls,
            detail=(
                f"items={len(deduped)} filtered={len(filtered_restricted)} "
                f"lineage_paths={len(lineage_strings)}"
            ),
        )
    )
    return {
        "metadata_evidence": deduped,
        "canonical_context": canonical_ctx,
        "filtered_restricted_assets": filtered_restricted,
        "permission_denied_reason": permission_denied_reason,
        "trace": trace,
        "errors": errors,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
