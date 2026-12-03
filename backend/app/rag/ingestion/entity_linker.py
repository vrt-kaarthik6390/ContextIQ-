"""Detect mentions of CECG metrics, glossary terms, datasets, and policies inside docs."""

from __future__ import annotations

import re

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph.ingestion.canonical import make_canonical_key
from app.context_graph.models import CGEntity
from app.governance.graph_sync import upsert_cg_edge, upsert_cg_node
from app.governance.models import GovGlossaryTerm, GovMetric
from app.rag.models import RagDocument

logger = structlog.get_logger("contextiq.rag.entity_linker")


def _contains_term(haystack: str, needle: str) -> bool:
    cleaned = needle.strip().lower()
    if len(cleaned) < 3:
        return False
    pattern = re.compile(rf"(?<![a-z0-9_]){re.escape(cleaned)}(?![a-z0-9_])", re.IGNORECASE)
    return bool(pattern.search(haystack))


async def link_document_to_graph(
    session: AsyncSession,
    doc: RagDocument,
    full_text: str,
) -> list[str]:
    """Create/update CECG `document` node and RELATES_TO links for mentioned entities."""
    ckey = make_canonical_key("document", doc.source_path)
    doc_node = await upsert_cg_node(
        session,
        entity_type="document",
        name=doc.title,
        qualified_name=doc.source_path.lower(),
        canonical_key=ckey,
        description=full_text[:300],
        attributes={
            "document_id": str(doc.id),
            "mime_type": doc.mime_type,
            "file_hash": doc.file_hash,
            "chunk_count": doc.chunk_count,
            "outdated": bool(doc.metadata_json.get("outdated", False)),
        },
        provider="document",
        provider_asset_id=doc.source_path,
        status="stale" if doc.status == "stale" else "active",
    )
    doc.entity_id = doc_node.id

    candidates = list(
        (
            await session.scalars(
                select(CGEntity).where(
                    CGEntity.type.in_(("business_metric", "glossary_term", "dataset", "policy"))
                )
            )
        ).all()
    )
    metrics = list((await session.scalars(select(GovMetric))).all())
    terms = list((await session.scalars(select(GovGlossaryTerm))).all())

    synonyms_by_entity: dict[object, list[str]] = {}
    for m in metrics:
        if m.entity_id:
            synonyms_by_entity[m.entity_id] = [m.name, m.display_name]
    for t in terms:
        if t.entity_id:
            synonyms_by_entity[t.entity_id] = [t.name, *(t.synonyms or [])]

    matched_keys: list[str] = []
    combined_text = f"{doc.title}\n{full_text}"

    for ent in candidates:
        terms_to_check = {ent.name, ent.qualified_name}
        terms_to_check.update(synonyms_by_entity.get(ent.id, []))
        matched_term = next((t for t in terms_to_check if _contains_term(combined_text, t)), None)
        if matched_term is None:
            continue
        await upsert_cg_edge(
            session,
            source_id=doc_node.id,
            target_id=ent.id,
            rel_type="RELATES_TO",
            attributes={"relation": "mentions", "matched_text": matched_term},
            provider="document",
            inferred=True,
            confidence=0.85,
        )
        matched_keys.append(ent.canonical_key)

    if matched_keys:
        logger.info(
            "document_entities_linked",
            document_id=str(doc.id),
            title=doc.title,
            matches=matched_keys,
        )
    return matched_keys
