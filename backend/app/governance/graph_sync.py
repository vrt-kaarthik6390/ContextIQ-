"""Synchronization helpers connecting governance records into PostgreSQL CECG tables."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph.ingestion.canonical import (
    cap_raw_payload,
    compute_raw_hash,
    make_canonical_key,
)
from app.context_graph.models import CGEntity, CGProvenance, CGRelationship
from app.governance.models import (
    GovGlossaryTerm,
    GovMetric,
    GovMetricSource,
    GovOwner,
    GovPolicy,
)


def _norm_text(value: str) -> str:
    return " ".join(value.strip().lower().split())


async def upsert_cg_node(
    session: AsyncSession,
    *,
    entity_type: str,
    name: str,
    qualified_name: str,
    canonical_key: str,
    description: str | None,
    attributes: dict[str, Any],
    provider: str,
    provider_asset_id: str,
    status: str = "active",
) -> CGEntity:
    """Create or update a CECG entity node and attach deduplicated provenance."""
    now = datetime.now(UTC)
    existing = await session.scalar(select(CGEntity).where(CGEntity.canonical_key == canonical_key))
    if existing is None:
        existing = CGEntity(
            type=entity_type,
            name=name[:255],
            qualified_name=qualified_name[:512],
            description=description,
            status=status,
            attributes=attributes,
            canonical_key=canonical_key[:550],
            last_synced_at=now,
            last_seen_at=now,
        )
        session.add(existing)
        await session.flush()
    else:
        existing.name = name[:255]
        existing.qualified_name = qualified_name[:512]
        if description:
            existing.description = description
        existing.status = status
        existing.attributes = {**existing.attributes, **attributes}
        existing.last_synced_at = now
        existing.last_seen_at = now
        await session.flush()

    raw_payload = {
        "canonical_key": canonical_key,
        "name": name,
        "description": description,
        "attributes": attributes,
    }
    raw_hash = compute_raw_hash(raw_payload)
    prov_exists = await session.scalar(
        select(CGProvenance.id).where(
            CGProvenance.object_kind == "entity",
            CGProvenance.object_id == existing.id,
            CGProvenance.provider == provider,
            CGProvenance.raw_hash == raw_hash,
        )
    )
    if prov_exists is None:
        session.add(
            CGProvenance(
                object_kind="entity",
                object_id=existing.id,
                provider=provider,
                provider_asset_id=provider_asset_id[:512],
                retrieval_path="native",
                retrieved_at=now,
                evidence={"source": "governance_sync"},
                raw_hash=raw_hash,
                raw_payload=cap_raw_payload(raw_payload),
            )
        )
    return existing


async def upsert_cg_edge(
    session: AsyncSession,
    *,
    source_id: UUID,
    target_id: UUID,
    rel_type: str,
    attributes: dict[str, Any] | None = None,
    provider: str = "governance",
    inferred: bool = False,
    confidence: float = 1.0,
) -> CGRelationship:
    """Create or update a directed CECG relationship and deduplicated provenance."""
    now = datetime.now(UTC)
    existing = await session.scalar(
        select(CGRelationship).where(
            CGRelationship.source_id == source_id,
            CGRelationship.target_id == target_id,
            CGRelationship.type == rel_type,
        )
    )
    attrs = dict(attributes or {})
    if existing is None:
        existing = CGRelationship(
            source_id=source_id,
            target_id=target_id,
            type=rel_type,
            attributes=attrs,
            inferred=inferred,
            confidence=confidence,
            last_seen_at=now,
        )
        session.add(existing)
        await session.flush()
    else:
        existing.attributes = {**existing.attributes, **attrs}
        existing.inferred = bool(existing.inferred and inferred)
        existing.confidence = max(existing.confidence, confidence)
        existing.last_seen_at = now
        await session.flush()

    raw_payload = {"source_id": str(source_id), "target_id": str(target_id), "type": rel_type}
    raw_hash = compute_raw_hash(raw_payload)
    prov_exists = await session.scalar(
        select(CGProvenance.id).where(
            CGProvenance.object_kind == "relationship",
            CGProvenance.object_id == existing.id,
            CGProvenance.provider == provider,
            CGProvenance.raw_hash == raw_hash,
        )
    )
    if prov_exists is None:
        session.add(
            CGProvenance(
                object_kind="relationship",
                object_id=existing.id,
                provider=provider,
                provider_asset_id=f"{source_id}->{target_id}:{rel_type}",
                retrieval_path="native",
                retrieved_at=now,
                evidence={"source": "governance_sync"},
                raw_hash=raw_hash,
                raw_payload=raw_payload,
            )
        )
    return existing


async def sync_owner_to_graph(session: AsyncSession, owner: GovOwner) -> CGEntity:
    """Ensure owner team/person exists as a CECG `owner` node."""
    ckey = make_canonical_key("owner", owner.normalized_name)
    node = await upsert_cg_node(
        session,
        entity_type="owner",
        name=owner.display_name or owner.name,
        qualified_name=owner.normalized_name,
        canonical_key=ckey,
        description=None,
        attributes={
            "owner_type": owner.owner_type,
            "role": owner.role,
            "contact": owner.contact,
            "gov_owner_id": str(owner.id),
        },
        provider=owner.source_provider,
        provider_asset_id=str(owner.id),
    )
    owner.entity_id = node.id
    return node


async def sync_glossary_term_to_graph(
    session: AsyncSession,
    term: GovGlossaryTerm,
) -> CGEntity:
    """Sync glossary term to CECG node plus OWNED_BY and dataset TAGGED_WITH edges."""
    same_name_count = len(
        (
            await session.scalars(
                select(GovGlossaryTerm.id).where(
                    GovGlossaryTerm.normalized_name == term.normalized_name
                )
            )
        ).all()
    )
    base_qn = _norm_text(f"{term.glossary_name}.{term.name}")
    ckey = (
        make_canonical_key("glossary_term", f"{base_qn}#{str(term.id)[:8]}")
        if same_name_count > 1 and term.source_provider == "local"
        else make_canonical_key("glossary_term", base_qn)
    )
    # Avoid colliding with an already assigned term on the same canonical_key
    holder = await session.scalar(select(CGEntity).where(CGEntity.canonical_key == ckey))
    if holder is not None and term.entity_id is not None and holder.id != term.entity_id:
        ckey = make_canonical_key("glossary_term", f"{base_qn}#{str(term.id)[:8]}")

    node = await upsert_cg_node(
        session,
        entity_type="glossary_term",
        name=term.name,
        qualified_name=base_qn,
        canonical_key=ckey,
        description=term.description,
        attributes={
            "glossary_name": term.glossary_name,
            "synonyms": list(term.synonyms),
            "governance_status": term.status,
            "gov_glossary_term_id": str(term.id),
        },
        provider=term.source_provider,
        provider_asset_id=term.provider_asset_id or str(term.id),
        status="active",
    )
    term.entity_id = node.id

    if term.owner_id is not None:
        owner = await session.get(GovOwner, term.owner_id)
        if owner is not None:
            owner_node = await sync_owner_to_graph(session, owner)
            await upsert_cg_edge(
                session,
                source_id=node.id,
                target_id=owner_node.id,
                rel_type="OWNED_BY",
                attributes={"role": owner.role},
                provider=term.source_provider,
            )

    for ds_ref in term.linked_dataset_keys:
        ck = ds_ref if ":" in ds_ref else make_canonical_key("dataset", ds_ref)
        ds_node = await session.scalar(select(CGEntity).where(CGEntity.canonical_key == ck))
        if ds_node is not None:
            await upsert_cg_edge(
                session,
                source_id=ds_node.id,
                target_id=node.id,
                rel_type="TAGGED_WITH",
                provider=term.source_provider,
            )
    return node


async def sync_metric_to_graph(
    session: AsyncSession,
    metric: GovMetric,
    sources: list[GovMetricSource],
) -> CGEntity:
    """Sync metric to CECG `business_metric` node and COMPUTED_FROM / DEFINED_BY / OWNED_BY."""
    ckey = f"business_metric:{metric.normalized_name}#{str(metric.id)[:8]}"
    qn = f"{metric.domain.lower() + '.' if metric.domain else ''}{metric.normalized_name}"
    node = await upsert_cg_node(
        session,
        entity_type="business_metric",
        name=metric.display_name,
        qualified_name=qn,
        canonical_key=ckey,
        description=metric.description or metric.formula_text,
        attributes={
            "formula_text": metric.formula_text,
            "sql_expression": metric.sql_expression,
            "sql_dialect": metric.sql_dialect,
            "grain": metric.grain,
            "time_dimension": metric.time_dimension,
            "unit": metric.unit,
            "domain": metric.domain,
            "governance_status": metric.status,
            "version": metric.version,
            "gov_metric_id": str(metric.id),
        },
        provider=metric.source_provider,
        provider_asset_id=str(metric.id),
        status="active",
    )
    metric.entity_id = node.id

    for owner_ref_id, role_label in (
        (metric.owner_id, "owner"),
        (metric.steward_id, "steward"),
    ):
        if owner_ref_id is None:
            continue
        owner = await session.get(GovOwner, owner_ref_id)
        if owner is not None:
            owner_node = await sync_owner_to_graph(session, owner)
            await upsert_cg_edge(
                session,
                source_id=node.id,
                target_id=owner_node.id,
                rel_type="OWNED_BY",
                attributes={"role": role_label},
                provider=metric.source_provider,
            )

    for src in sources:
        ds_ckey = make_canonical_key("dataset", src.dataset_qualified_name)
        ds_node = await session.scalar(select(CGEntity).where(CGEntity.canonical_key == ds_ckey))
        if ds_node is None:
            ds_node = await upsert_cg_node(
                session,
                entity_type="dataset",
                name=src.dataset_qualified_name.split(".")[-1],
                qualified_name=src.dataset_qualified_name.lower(),
                canonical_key=ds_ckey,
                description=None,
                attributes={"placeholder": True},
                provider="governance",
                provider_asset_id=src.dataset_qualified_name,
            )
        src.dataset_entity_id = ds_node.id
        target_id = ds_node.id

        if src.column_name:
            col_qn = f"{src.dataset_qualified_name}.{src.column_name}".lower()
            col_ckey = make_canonical_key("column", col_qn)
            col_node = await session.scalar(
                select(CGEntity).where(CGEntity.canonical_key == col_ckey)
            )
            if col_node is not None:
                src.column_entity_id = col_node.id
                target_id = col_node.id

        await upsert_cg_edge(
            session,
            source_id=node.id,
            target_id=target_id,
            rel_type="COMPUTED_FROM",
            attributes={"role": src.role},
            provider=metric.source_provider,
        )

    for term_id_str in metric.glossary_term_ids:
        try:
            term = await session.get(GovGlossaryTerm, UUID(str(term_id_str)))
        except ValueError:
            term = None
        if term is not None and term.entity_id is not None:
            await upsert_cg_edge(
                session,
                source_id=node.id,
                target_id=term.entity_id,
                rel_type="DEFINED_BY",
                provider=metric.source_provider,
            )

    for dep_id_str in metric.depends_on_metric_ids:
        try:
            dep_metric = await session.get(GovMetric, UUID(str(dep_id_str)))
        except ValueError:
            dep_metric = None
        if dep_metric is not None and dep_metric.entity_id is not None:
            await upsert_cg_edge(
                session,
                source_id=node.id,
                target_id=dep_metric.entity_id,
                rel_type="DERIVED_FROM",
                provider=metric.source_provider,
            )

    return node


async def sync_policy_to_graph(session: AsyncSession, policy: GovPolicy) -> CGEntity:
    """Sync governance policy into CECG `policy` node and GOVERNED_BY edges."""
    ckey = make_canonical_key("policy", policy.normalized_name)
    node = await upsert_cg_node(
        session,
        entity_type="policy",
        name=policy.name,
        qualified_name=policy.normalized_name,
        canonical_key=ckey,
        description=policy.rule_text,
        attributes={
            "sensitivity_class": policy.sensitivity_class,
            "applies_to_classes": list(policy.applies_to_classes),
            "applies_to_entities": list(policy.applies_to_entities),
            "gov_policy_id": str(policy.id),
        },
        provider=policy.source_provider,
        provider_asset_id=str(policy.id),
    )
    policy.entity_id = node.id

    if policy.owner_id is not None:
        owner = await session.get(GovOwner, policy.owner_id)
        if owner is not None:
            owner_node = await sync_owner_to_graph(session, owner)
            await upsert_cg_edge(
                session,
                source_id=node.id,
                target_id=owner_node.id,
                rel_type="OWNED_BY",
                provider=policy.source_provider,
            )

    for target_ref in policy.applies_to_entities:
        cleaned = target_ref.strip().lower()
        if ":" in cleaned:
            target_node = await session.scalar(
                select(CGEntity).where(CGEntity.canonical_key == cleaned)
            )
        else:
            target_node = await session.scalar(
                select(CGEntity).where(CGEntity.qualified_name == cleaned)
            )
        if target_node is not None:
            await upsert_cg_edge(
                session,
                source_id=target_node.id,
                target_id=node.id,
                rel_type="GOVERNED_BY",
                attributes={"sensitivity_class": policy.sensitivity_class},
                provider=policy.source_provider,
            )

    return node
