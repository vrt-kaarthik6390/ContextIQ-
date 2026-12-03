"""Metadata-first Hybrid RAG retriever combining CECG, governance, and ChromaDB."""

from __future__ import annotations

import re
import time
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph.models import CGEntity, CGProvenance, CGRelationship
from app.governance.models import GovConflict, GovGlossaryTerm, GovMetric, GovOwner
from app.llm.base import EmbeddingClient
from app.rag.models import RagDocument
from app.rag.schemas import (
    DocumentEvidenceItem,
    EvidenceProvenance,
    GraphEvidenceItem,
    RetrievedContext,
)
from app.rag.vectorstore import VectorStore

_WORD_RE = re.compile(r"[a-z0-9_]+")
_STOPWORDS = {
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
    "who",
    "which",
    "does",
    "do",
    "on",
    "with",
    "by",
}


def compute_rrf_score(rank: int, weight: float, k: int = 60) -> float:
    """Compute weighted Reciprocal Rank Fusion term `weight / (k + rank)` (1-indexed rank)."""
    return weight / float(k + max(1, rank))


def compute_authority_multiplier(
    *,
    authority_level: str,
    governance_status: str | None = None,
    is_outdated: bool = False,
) -> float:
    """Compute deterministic authority weight prioritizing approved, fresh context."""
    if is_outdated or governance_status == "deprecated":
        return 0.50
    if governance_status == "approved" and authority_level == "authoritative":
        return 1.35
    if governance_status == "approved":
        return 1.05
    if authority_level == "authoritative":
        return 1.15
    if authority_level == "provisional":
        return 0.90
    return 0.55


def _stem_token(tok: str) -> str:
    return tok[:-1] if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss") else tok


def _extract_query_terms(query: str) -> set[str]:
    tokens = [
        _stem_token(t)
        for t in _WORD_RE.findall(query.lower())
        if t not in _STOPWORDS and len(t) >= 2
    ]
    terms = set(tokens)
    for i in range(len(tokens) - 1):
        terms.add(f"{tokens[i]} {tokens[i + 1]}")
    terms.add(" ".join(tokens))
    return {t for t in terms if t}


def _match_score(query_norm: str, query_tokens: set[str], candidate_strings: list[str]) -> float:
    best = 0.0
    for raw in candidate_strings:
        c = " ".join(raw.strip().lower().split())
        if not c or len(c) < 2:
            continue
        if c == query_norm:
            best = max(best, 1.0)
        elif re.search(rf"(?<![a-z0-9_]){re.escape(c)}(?![a-z0-9_])", query_norm):
            best = max(best, 0.95)
        else:
            cand_tokens = {
                _stem_token(t) for t in _WORD_RE.findall(c) if t not in _STOPWORDS and len(t) >= 2
            }
            if cand_tokens:
                overlap = len(cand_tokens & query_tokens) / len(cand_tokens)
                if overlap >= 0.5:
                    best = max(best, 0.70 * overlap)
    return best


class HybridRetriever:
    """Metadata-first Hybrid RAG combining CECG/governance and vector retrieval via RRF."""

    def __init__(
        self,
        *,
        embedding_client: EmbeddingClient,
        vector_store: VectorStore,
        graph_weight: float = 0.55,
        vector_weight: float = 0.45,
        rrf_k: int = 60,
    ) -> None:
        self.embedding_client = embedding_client
        self.vector_store = vector_store
        self.graph_weight = graph_weight
        self.vector_weight = vector_weight
        self.rrf_k = max(1, rrf_k)

    async def retrieve(
        self,
        session: AsyncSession,
        query: str,
        *,
        top_k: int = 6,
    ) -> RetrievedContext:
        """Execute 4-stage metadata-first retrieval and return attributed evidence."""
        started = time.perf_counter()
        query_norm = " ".join(_WORD_RE.findall(query.lower()))
        query_tokens = _extract_query_terms(query)

        # Load metadata graph, governance records, conflicts, provenance, and docs cleanly
        entities = list((await session.scalars(select(CGEntity))).all())
        relationships = list((await session.scalars(select(CGRelationship))).all())
        metrics = list((await session.scalars(select(GovMetric))).all())
        terms = list((await session.scalars(select(GovGlossaryTerm))).all())
        owners = {o.id: o for o in (await session.scalars(select(GovOwner))).all()}
        conflicts = list((await session.scalars(select(GovConflict))).all())
        docs_by_id = {str(d.id): d for d in (await session.scalars(select(RagDocument))).all()}

        entities_by_id = {e.id: e for e in entities}
        prov_rows = list(
            (
                await session.scalars(
                    select(CGProvenance).where(CGProvenance.object_kind == "entity")
                )
            ).all()
        )
        prov_by_eid: dict[UUID, list[CGProvenance]] = {}
        for p in prov_rows:
            prov_by_eid.setdefault(p.object_id, []).append(p)

        # Conflict lookup by entity_id or governance id
        open_conflicts_by_oid: dict[str, list[GovConflict]] = {}
        resolved_conflicts_by_oid: dict[str, list[GovConflict]] = {}
        for c in conflicts:
            target_map = open_conflicts_by_oid if c.status == "open" else resolved_conflicts_by_oid
            for obj in c.involved_objects or []:
                for key in ("id", "entity_id"):
                    val = obj.get(key)
                    if val:
                        target_map.setdefault(str(val), []).append(c)

        # Stage 1 & 2: Resolve metrics, glossary terms, and CECG entities + expand neighbors
        raw_graph_candidates: list[tuple[float, GraphEvidenceItem]] = []
        resolved_entity_ids: set[UUID] = set()
        warnings: list[str] = []

        def _expand_neighbors(eid: UUID | None) -> list[str]:
            if eid is None:
                return []
            rel_labels: list[str] = []
            for r in relationships:
                if r.source_id == eid and r.type in (
                    "OWNED_BY",
                    "COMPUTED_FROM",
                    "DEFINED_BY",
                    "GOVERNED_BY",
                    "TAGGED_WITH",
                    "DERIVED_FROM",
                ):
                    tgt = entities_by_id.get(r.target_id)
                    if tgt is not None:
                        rel_labels.append(f"{r.type}:{tgt.qualified_name}")
            return sorted(set(rel_labels))

        # 1a. Resolve Glossary Terms (checking name + synonyms)
        for t in terms:
            cand_names = [t.name, t.normalized_name, *(t.synonyms or [])]
            score = _match_score(query_norm, query_tokens, cand_names)
            if score <= 0.0:
                continue
            if t.entity_id:
                resolved_entity_ids.add(t.entity_id)
            open_cs = open_conflicts_by_oid.get(str(t.id), []) + (
                open_conflicts_by_oid.get(str(t.entity_id), []) if t.entity_id else []
            )
            res_cs = resolved_conflicts_by_oid.get(str(t.id), [])
            authority: Any
            if t.status == "deprecated" or any(
                c.conflict_type in ("conflicting_definition", "cross_provider_mismatch")
                for c in open_cs
            ):
                authority = "unreliable"
            elif t.status == "approved" and t.owner_id is not None and not open_cs:
                authority = "authoritative"
            else:
                authority = "provisional"

            for c in open_cs:
                warnings.append(f"[{c.conflict_type}] {c.suggested_resolution}")
            for c in res_cs:
                warnings.append(
                    f"Competing definition note on '{t.name}': "
                    f"{c.resolution_notes or c.suggested_resolution}"
                )

            owner = owners.get(t.owner_id) if t.owner_id else None
            owner_txt = f" (owner: {owner.display_name or owner.name})" if owner else ""
            raw_graph_candidates.append(
                (
                    score,
                    GraphEvidenceItem(
                        source_type="glossary_term",
                        source_id=str(t.id),
                        title=f"{t.name} [{t.status}]",
                        section_path=f"{t.glossary_name} > {t.name}",
                        content=f"{t.description or ''}{owner_txt}".strip(),
                        authority_level=authority,
                        governance_status=t.status,
                        score=score,
                        provenance=EvidenceProvenance(
                            provider=t.source_provider,
                            retrieval_path="native",
                            ingested_or_synced_at=t.updated_at,
                            details={"synonyms": list(t.synonyms or []), "status": t.status},
                        ),
                        related=_expand_neighbors(t.entity_id),
                    ),
                )
            )

        # 1b. Resolve Business Metrics
        for m in metrics:
            score = _match_score(
                query_norm, query_tokens, [m.name, m.display_name, m.normalized_name]
            )
            if score <= 0.0:
                continue
            if m.entity_id:
                resolved_entity_ids.add(m.entity_id)
            open_cs = open_conflicts_by_oid.get(str(m.id), []) + (
                open_conflicts_by_oid.get(str(m.entity_id), []) if m.entity_id else []
            )
            blocking_types = (
                "conflicting_definition",
                "stale_source",
                "deprecated_referenced",
            )
            if m.status == "deprecated" or any(c.conflict_type in blocking_types for c in open_cs):
                authority = "unreliable"
            elif m.status == "approved" and m.owner_id is not None and not open_cs:
                authority = "authoritative"
            else:
                authority = "provisional"

            for c in open_cs:
                warnings.append(f"[{c.conflict_type}] {c.suggested_resolution}")

            owner = owners.get(m.owner_id) if m.owner_id else None
            owner_txt = owner.display_name or owner.name if owner else "Unassigned"
            content = (
                f"{m.description or ''} Formula: {m.formula_text}. "
                f"Grain: {m.grain or 'unspecified'}. Owner: {owner_txt}."
            ).strip()
            raw_graph_candidates.append(
                (
                    score,
                    GraphEvidenceItem(
                        source_type="metric",
                        source_id=str(m.id),
                        title=f"{m.display_name} [{m.status}]",
                        section_path=f"Metrics > {m.domain or 'General'} > {m.display_name}",
                        content=content,
                        authority_level=authority,
                        governance_status=m.status,
                        score=score,
                        provenance=EvidenceProvenance(
                            provider=m.source_provider,
                            retrieval_path="native",
                            ingested_or_synced_at=m.updated_at,
                            details={"status": m.status, "version": m.version},
                        ),
                        related=_expand_neighbors(m.entity_id),
                    ),
                )
            )

        # 1c. Resolve Dataset / Policy / Owner CECG entities not already represented above
        represented_eids = {m.entity_id for m in metrics if m.entity_id} | {
            t.entity_id for t in terms if t.entity_id
        }
        for ent in entities:
            if ent.id in represented_eids or ent.type not in ("dataset", "policy", "column"):
                continue
            score = _match_score(query_norm, query_tokens, [ent.name, ent.qualified_name])
            if score <= 0.0:
                continue
            resolved_entity_ids.add(ent.id)
            ent_prov = prov_by_eid.get(ent.id, [])
            top_prov = ent_prov[0] if ent_prov else None
            ent_authority = (
                "unreliable"
                if ent.status in ("stale", "removed") or ent.is_stale
                else ("authoritative" if ent.type == "policy" else "provisional")
            )
            stype = (
                "policy"
                if ent.type == "policy"
                else ("column" if ent.type == "column" else "dataset")
            )
            raw_graph_candidates.append(
                (
                    score,
                    GraphEvidenceItem(
                        source_type=stype,  # type: ignore[arg-type]
                        source_id=str(ent.id),
                        title=ent.qualified_name,
                        section_path=f"CECG > {ent.type} > {ent.qualified_name}",
                        content=ent.description or ent.qualified_name,
                        authority_level=ent_authority,
                        governance_status=ent.status,
                        score=score,
                        provenance=EvidenceProvenance(
                            provider=top_prov.provider if top_prov else "cecg",
                            retrieval_path=top_prov.retrieval_path if top_prov else "native",
                            ingested_or_synced_at=ent.last_synced_at or ent.updated_at,
                        ),
                        related=_expand_neighbors(ent.id),
                    ),
                )
            )

        # Rank graph candidates with RRF + authority weighting
        raw_graph_candidates.sort(
            key=lambda pair: (
                pair[0]
                * compute_authority_multiplier(
                    authority_level=pair[1].authority_level,
                    governance_status=pair[1].governance_status,
                )
            ),
            reverse=True,
        )
        graph_evidence: list[GraphEvidenceItem] = []
        for rank_idx, (raw_sim, item) in enumerate(raw_graph_candidates[:top_k], start=1):
            mult = compute_authority_multiplier(
                authority_level=item.authority_level,
                governance_status=item.governance_status,
            )
            item.score = round(
                compute_rrf_score(rank_idx, self.graph_weight, self.rrf_k) * mult + raw_sim * 0.01,
                6,
            )
            graph_evidence.append(item)

        # Stage 3: Vector search over ChromaDB document chunks + entity-link boosting
        query_vec = await self.embedding_client.embed_query(query)
        vec_hits = await self.vector_store.query(query_vec, top_k=max(top_k * 2, 10))

        # Map document entity_ids linked to resolved entities
        linked_docs_by_entity: dict[UUID, list[str]] = {}
        for r in relationships:
            if r.type in ("RELATES_TO", "REFERENCES") and r.target_id in resolved_entity_ids:
                doc_ent = entities_by_id.get(r.source_id)
                tgt_ent = entities_by_id.get(r.target_id)
                if doc_ent is not None and doc_ent.type == "document" and tgt_ent is not None:
                    doc_uuid_str = str(doc_ent.attributes.get("document_id") or "")
                    if doc_uuid_str:
                        linked_docs_by_entity.setdefault(doc_ent.id, []).append(
                            tgt_ent.canonical_key
                        )

        doc_id_to_links: dict[str, list[str]] = {}
        for doc_ent_id, keys in linked_docs_by_entity.items():
            ent = entities_by_id.get(doc_ent_id)
            if ent and ent.attributes.get("document_id"):
                doc_id_to_links[str(ent.attributes["document_id"])] = sorted(set(keys))

        doc_candidates: list[DocumentEvidenceItem] = []
        for rank_idx, hit in enumerate(vec_hits, start=1):
            doc_id_str = str(hit.metadata.get("document_id") or "")
            doc_row = docs_by_id.get(doc_id_str)
            is_outdated = bool(
                hit.metadata.get("outdated")
                or (
                    doc_row is not None
                    and (doc_row.status == "stale" or doc_row.metadata_json.get("outdated"))
                )
            )
            matched_ents = doc_id_to_links.get(doc_id_str, [])
            rrf_vec = compute_rrf_score(rank_idx, self.vector_weight, self.rrf_k)
            if matched_ents:
                rrf_vec += compute_rrf_score(1, self.graph_weight * 0.5, self.rrf_k)
            mult = compute_authority_multiplier(
                authority_level="unreliable" if is_outdated else "provisional",
                is_outdated=is_outdated,
            )
            final_score = round((rrf_vec + max(0.0, hit.score) * 0.01) * mult, 6)
            doc_title = str(hit.metadata.get("title") or (doc_row.title if doc_row else "Document"))
            sec_path = str(hit.metadata.get("section_path") or doc_title)
            src_path = str(
                hit.metadata.get("source_path") or (doc_row.source_path if doc_row else "")
            )
            raw_page = hit.metadata.get("page")
            page_num = int(raw_page) if isinstance(raw_page, int) and raw_page > 0 else None

            if is_outdated:
                warnings.append(
                    f"Retrieved outdated document '{doc_title}' ({sec_path}) which may conflict "
                    "with current approved definitions."
                )

            doc_candidates.append(
                DocumentEvidenceItem(
                    source_id=hit.id,
                    document_id=doc_id_str,
                    title=doc_title,
                    section_path=sec_path,
                    page=page_num,
                    chunk_index=int(hit.metadata.get("chunk_index", 0)),
                    content=hit.text,
                    authority_level="unreliable" if is_outdated else "provisional",
                    score=final_score,
                    provenance=EvidenceProvenance(
                        provider="chromadb",
                        retrieval_path="native",
                        source_path=src_path or None,
                        ingested_or_synced_at=doc_row.ingested_at if doc_row else None,
                        details={"outdated": is_outdated, "similarity": round(hit.score, 4)},
                    ),
                    matched_entities=matched_ents,
                )
            )

        doc_candidates.sort(key=lambda d: d.score, reverse=True)
        document_evidence = doc_candidates[:top_k]

        scores: dict[str, float] = {}
        for g in graph_evidence:
            scores[f"{g.source_type}:{g.source_id}"] = g.score
        for d in document_evidence:
            scores[f"doc:{d.source_id}"] = d.score

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        dedup_warnings = list(dict.fromkeys(warnings))
        return RetrievedContext(
            query=query,
            mode="hybrid",
            graph_evidence=graph_evidence,
            document_evidence=document_evidence,
            scores=scores,
            warnings=dedup_warnings,
            elapsed_ms=elapsed_ms,
        )
