"""Assemble unified canonical context and filter irrelevant vector noise."""

from __future__ import annotations

import re
import time
from typing import Any

from app.agents.nodes.common import build_trace_entry
from app.agents.state import AgentState, MetricSummary, SourceCitation

_TOK_RE = re.compile(r"[a-z0-9_]+")
_STOP = {
    "what",
    "is",
    "an",
    "a",
    "the",
    "how",
    "are",
    "in",
    "for",
    "of",
    "to",
    "and",
    "or",
    "with",
    "on",
    "by",
    "from",
    "explain",
    "tell",
    "me",
    "about",
    "describe",
    "metric",
    "metrics",
    "definition",
    "defined",
    "define",
    "meaning",
    "formula",
    "who",
    "owns",
    "does",
    "do",
    "our",
    "we",
    "which",
    "where",
    "when",
    "can",
    "show",
    "give",
    "find",
    "list",
}


def _relevant_doc_chunk(question: str, chunk: dict[str, Any], has_graph_hits: bool) -> bool:
    sim = float((chunk.get("provenance") or {}).get("details", {}).get("similarity", 0.0))
    if chunk.get("matched_entities") and sim >= 0.10:
        return True
    q_tokens = {t for t in _TOK_RE.findall(question.lower()) if t not in _STOP and len(t) >= 3}
    text = (
        f"{chunk.get('title', '')} {chunk.get('section_path', '')} {chunk.get('content', '')}"
    ).lower()
    overlap = sum(1 for tok in q_tokens if tok in text)
    if overlap > 0 and sim >= 0.05:
        return True
    return has_graph_hits and sim >= 0.35


async def run_normalize_context(state: AgentState) -> dict[str, Any]:
    """Assemble primary metric, owner, lineage, and deduplicated attributed sources."""
    started = time.perf_counter()
    meta_items = list(state.get("metadata_evidence") or [])
    schema_items = list(state.get("schema_context") or [])
    raw_doc_items = list(state.get("document_evidence") or [])
    has_graph = len(meta_items) > 0 or len(schema_items) > 0

    doc_items = [c for c in raw_doc_items if _relevant_doc_chunk(state["question"], c, has_graph)]

    sources: list[dict[str, Any]] = []
    seen_source_ids: set[str] = set()
    primary_metric: dict[str, Any] | None = None
    owner_name: str | None = None
    lineage_list: list[str] = list((state.get("canonical_context") or {}).get("lineage") or [])
    security_warnings: list[str] = list(
        (state.get("canonical_context") or {}).get("security_warnings") or []
    )

    for m in meta_items:
        sid = str(m.get("source_id") or "")
        if sid and sid not in seen_source_ids:
            seen_source_ids.add(sid)
            prov = m.get("provenance") or {}
            r_path = str(prov.get("retrieval_path") or "native")
            if r_path not in ("native", "mcp", "local"):
                r_path = "native"
            sources.append(
                SourceCitation(
                    source_id=sid,
                    source_type=str(m.get("source_type") or "metadata"),
                    title=str(m.get("title") or sid),
                    section_path=m.get("section_path"),
                    provider=str(prov.get("provider") or "cecg"),
                    authority_level=m.get("authority_level") or "provisional",
                    snippet=str(m.get("content") or "")[:240],
                    retrieval_path=r_path,  # type: ignore[arg-type]
                    retrieved_at=prov.get("retrieved_at"),
                    freshness=prov.get("freshness"),
                ).model_dump(mode="json")
            )
        if primary_metric is None and m.get("source_type") in ("metric", "glossary_term"):
            base_m_name = str(m.get("title") or "").split(" [", 1)[0].strip()
            q_low = state["question"].lower()
            m_toks = {t for t in _TOK_RE.findall(base_m_name.lower()) if len(t) >= 3}
            q_toks = set(_TOK_RE.findall(q_low))
            intent = state.get("intent", "metric_definition")
            matched_metric = bool(
                intent != "analytics_query"
                or (
                    m_toks
                    and (base_m_name.lower() in q_low or len(m_toks & q_toks) / len(m_toks) >= 0.5)
                )
            )
            if matched_metric:
                primary_metric = MetricSummary(
                    name=base_m_name,
                    definition=str(m.get("content") or ""),
                    approval_status=m.get("governance_status"),
                ).model_dump(mode="json")
        if owner_name is None:
            for rel in m.get("related") or []:
                if isinstance(rel, str) and rel.startswith("OWNED_BY:"):
                    owner_name = rel.split(":", 1)[1]
                    break
        for rel in m.get("related") or []:
            if (
                isinstance(rel, str)
                and (rel.startswith("upstream:") or rel.startswith("downstream:"))
                and rel not in lineage_list
            ):
                lineage_list.append(rel)

    for s in schema_items:
        sid = str(s.get("source_id") or "")
        if sid and sid not in seen_source_ids:
            seen_source_ids.add(sid)
            prov = s.get("provenance") or {}
            sources.append(
                SourceCitation(
                    source_id=sid,
                    source_type="schema_table",
                    title=str(s.get("title") or sid),
                    section_path=s.get("section_path"),
                    provider=str(s.get("provider") or "database_adapter"),
                    authority_level="provisional",
                    snippet=str(s.get("content") or "")[:240],
                    retrieval_path="native",
                    retrieved_at=prov.get("retrieved_at"),
                    freshness=prov.get("freshness") or "fresh",
                ).model_dump(mode="json")
            )

    for d in doc_items:
        sid = str(d.get("source_id") or "")
        if sid and sid not in seen_source_ids:
            seen_source_ids.add(sid)
            prov = d.get("provenance") or {}
            sources.append(
                SourceCitation(
                    source_id=sid,
                    source_type="document_chunk",
                    title=str(d.get("title") or "Document"),
                    section_path=d.get("section_path"),
                    provider=str(prov.get("provider") or "chromadb"),
                    authority_level=d.get("authority_level") or "provisional",
                    snippet=str(d.get("content") or "")[:240],
                    retrieval_path="local",
                    retrieved_at=prov.get("retrieved_at"),
                    freshness=prov.get("freshness") or "fresh",
                ).model_dump(mode="json")
            )

    canonical = {
        "primary_metric": primary_metric,
        "owner": owner_name,
        "lineage": lineage_list,
        "sources": sources,
        "security_warnings": security_warnings,
    }
    trace = [
        *list(state.get("trace") or []),
        build_trace_entry(
            "normalize_context",
            started,
            tool_calls=["context.normalize"],
            detail=f"sources={len(sources)} filtered_docs={len(doc_items)}",
        ),
    ]
    return {
        "document_evidence": doc_items,
        "canonical_context": canonical,
        "trace": trace,
        "step_count": int(state.get("step_count", 0)) + 1,
    }
