"""Retrieve graph entities, metrics, glossary terms, lineage, and catalog metadata."""

from __future__ import annotations

import contextlib
import time
from typing import Any
from uuid import UUID

from app.agents.nodes.common import build_trace_entry
from app.agents.runtime import AgentRuntime
from app.agents.state import AgentState
from app.context_graph import repository as cg_repo
from app.context_graph.models import CGEntity
from app.governance.models import GovMetric


async def run_retrieve_metadata(state: AgentState, runtime: AgentRuntime) -> dict[str, Any]:
    """Resolve entities against CECG/governance, expand lineage, and query catalog if planned."""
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

    tool_calls: list[str] = ["hybrid_retriever.graph", "cecg.lineage"]
    items: list[dict[str, Any]] = []
    lineage_strings: list[str] = []

    async with runtime.session_factory() as session:
        # Use HybridRetriever's graph stage to resolve metrics, glossary terms, datasets, policies
        hybrid_ctx = await runtime.hybrid_retriever.retrieve(session, state["question"], top_k=8)
        for g in hybrid_ctx.graph_evidence:
            items.append(g.model_dump(mode="json"))

        # Expand recursive CTE lineage if dataset/metric entities matched or intent is lineage
        candidate_entity_ids: list[UUID] = []
        for g in hybrid_ctx.graph_evidence:
            if g.source_type in ("dataset", "column"):
                with contextlib.suppress(ValueError):
                    candidate_entity_ids.append(UUID(g.source_id))
            elif g.source_type == "metric":
                with contextlib.suppress(ValueError):
                    m = await session.get(GovMetric, UUID(g.source_id))
                    if m and m.entity_id:
                        candidate_entity_ids.append(m.entity_id)

        if not candidate_entity_ids and state.get("intent") == "lineage":
            # Fallback trigram/substring lookup in cg_entities
            for token in state["question"].replace("?", "").split():
                if len(token) >= 4:
                    hits, _ = await cg_repo.search_entities(session, q=token, limit=3)
                    for h in hits:
                        if h.type in ("dataset", "business_metric"):
                            candidate_entity_ids.append(h.id)

        for eid in list(dict.fromkeys(candidate_entity_ids))[:3]:
            for direction in ("upstream", "downstream"):
                root, _nodes, paths, _ms = await cg_repo.traverse_lineage(
                    session, eid, direction=direction, max_depth=4
                )
                if root is None:
                    continue
                for path in paths:
                    arrow = " <- " if direction == "upstream" else " -> "
                    hops = [root.qualified_name] + [
                        (
                            s.target_qualified_name
                            if direction == "upstream"
                            else s.source_qualified_name
                        )
                        for s in path.steps
                    ]
                    edge_line = f"{direction}: " + arrow.join(hops)
                    if edge_line not in lineage_strings:
                        lineage_strings.append(edge_line)
                    # Also ensure upstream/downstream dataset appears in metadata_evidence
                    if len(items) < 12:
                        ent_orm = await session.get(CGEntity, path.target_entity.id)
                        if ent_orm is not None:
                            items.append(
                                {
                                    "source_type": (
                                        "metric"
                                        if ent_orm.type == "business_metric"
                                        else ent_orm.type
                                    ),
                                    "source_id": str(ent_orm.id),
                                    "title": ent_orm.qualified_name,
                                    "section_path": (
                                        f"Lineage ({direction}) > {ent_orm.qualified_name}"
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
                                    },
                                    "related": [],
                                }
                            )

        # Optional MetadataAdapter enrichment via FallbackMetadataAdapter when planned
        if plan.get("use_metadata_provider"):
            tool_calls.append("metadata_adapter.search_assets")
            runtime.metadata_provider_calls += 1
            try:
                adapter = await runtime.metadata_factory.resolve_adapter(session)
                try:
                    assets = await adapter.search_assets(state["question"], limit=3)
                    for a in assets:
                        items.append(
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
                                },
                                "related": [f"OWNED_BY:{o.name}" for o in a.owners],
                            }
                        )
                finally:
                    await adapter.close()
            except Exception as exc:
                errors.append(f"Metadata provider lookup degraded gracefully: {exc}")

    # Deduplicate by (source_type, source_id)
    deduped: list[dict[str, Any]] = []
    seen_ids: set[tuple[str, str]] = set()
    for it in items:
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
            detail=f"items={len(deduped)} lineage_paths={len(lineage_strings)}",
        )
    )
    return {
        "metadata_evidence": deduped,
        "canonical_context": canonical_ctx,
        "trace": trace,
        "errors": errors,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
