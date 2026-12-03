"""PostgreSQL repository and recursive CTE lineage traversal for the CECG."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import Text, bindparam, desc, func, or_, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph.models import CGEntity, CGProvenance, CGRelationship, CGSyncRun
from app.context_graph.schemas import (
    EntitySummary,
    FreshnessReportResponse,
    ImpactAnalysisResponse,
    LineagePath,
    LineageStep,
    NeighborResponse,
    ProviderFreshnessSummary,
    RelationshipEdgeView,
    StaleEntityInfo,
)

DEFAULT_LINEAGE_REL_TYPES: tuple[str, ...] = (
    "DERIVED_FROM",
    "COMPUTED_FROM",
    "REFERENCES",
    "USED_IN",
)
IMPACT_REL_TYPES: tuple[str, ...] = (
    "DERIVED_FROM",
    "COMPUTED_FROM",
    "REFERENCES",
    "USED_IN",
    "DEFINED_BY",
)
HARD_MAX_DEPTH = 10


async def get_entity(session: AsyncSession, entity_id: UUID) -> CGEntity | None:
    """Return an entity by UUID or None."""
    return await session.get(CGEntity, entity_id)


async def get_entity_by_canonical_key(session: AsyncSession, canonical_key: str) -> CGEntity | None:
    """Return an entity by deterministic canonical key or None."""
    stmt = select(CGEntity).where(CGEntity.canonical_key == canonical_key)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_provenance_for_object(
    session: AsyncSession,
    object_kind: Literal["entity", "relationship"],
    object_id: UUID,
) -> list[CGProvenance]:
    """Return all multi-source provenance rows attached to an entity or relationship."""
    stmt = (
        select(CGProvenance)
        .where(CGProvenance.object_kind == object_kind, CGProvenance.object_id == object_id)
        .order_by(desc(CGProvenance.retrieved_at), CGProvenance.provider)
    )
    return list((await session.execute(stmt)).scalars().all())


async def get_relationship_provenance_summary(
    session: AsyncSession,
    relationship_ids: list[UUID],
) -> dict[UUID, tuple[list[str], list[str]]]:
    """Return `(providers, retrieval_paths)` per relationship UUID."""
    if not relationship_ids:
        return {}
    stmt = select(
        CGProvenance.object_id,
        CGProvenance.provider,
        CGProvenance.retrieval_path,
    ).where(
        CGProvenance.object_kind == "relationship",
        CGProvenance.object_id.in_(relationship_ids),
    )
    rows = (await session.execute(stmt)).all()
    grouped: dict[UUID, tuple[set[str], set[str]]] = {}
    for oid, provider, rpath in rows:
        provs, paths = grouped.setdefault(oid, (set(), set()))
        provs.add(provider)
        paths.add(rpath)
    return {oid: (sorted(provs), sorted(paths)) for oid, (provs, paths) in grouped.items()}


async def search_entities(
    session: AsyncSession,
    q: str | None = None,
    entity_type: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[CGEntity], int]:
    """Search canonical entities with trigram/ILIKE matching and filters."""
    conditions = []
    if entity_type:
        conditions.append(CGEntity.type == entity_type)
    if status:
        conditions.append(CGEntity.status == status)

    cleaned_q = q.strip() if q else ""
    if cleaned_q:
        pattern = f"%{cleaned_q}%"
        conditions.append(
            or_(
                CGEntity.name.ilike(pattern),
                CGEntity.qualified_name.ilike(pattern),
                CGEntity.description.ilike(pattern),
                func.similarity(CGEntity.qualified_name, cleaned_q) > 0.15,
            )
        )

    count_stmt = select(func.count()).select_from(CGEntity)
    if conditions:
        count_stmt = count_stmt.where(*conditions)
    total = int((await session.execute(count_stmt)).scalar_one())

    query_stmt = select(CGEntity)
    if conditions:
        query_stmt = query_stmt.where(*conditions)
    if cleaned_q:
        query_stmt = query_stmt.order_by(
            desc(func.similarity(CGEntity.qualified_name, cleaned_q)),
            CGEntity.type,
            CGEntity.qualified_name,
        )
    else:
        query_stmt = query_stmt.order_by(CGEntity.type, CGEntity.qualified_name)

    query_stmt = query_stmt.limit(limit).offset(offset)
    rows = list((await session.execute(query_stmt)).scalars().all())
    return rows, total


async def get_neighbors(
    session: AsyncSession,
    entity_id: UUID,
    rel_types: list[str] | None = None,
    direction: Literal["both", "outgoing", "incoming"] = "both",
) -> list[NeighborResponse]:
    """Return 1-hop incoming/outgoing neighbors together with edge provenance."""
    rels: list[tuple[Literal["outgoing", "incoming"], CGRelationship]] = []

    if direction in ("both", "outgoing"):
        out_stmt = select(CGRelationship).where(CGRelationship.source_id == entity_id)
        if rel_types:
            out_stmt = out_stmt.where(CGRelationship.type.in_(rel_types))
        for r in (await session.execute(out_stmt)).scalars().all():
            rels.append(("outgoing", r))

    if direction in ("both", "incoming"):
        in_stmt = select(CGRelationship).where(CGRelationship.target_id == entity_id)
        if rel_types:
            in_stmt = in_stmt.where(CGRelationship.type.in_(rel_types))
        for r in (await session.execute(in_stmt)).scalars().all():
            rels.append(("incoming", r))

    if not rels:
        return []

    neighbor_ids = list({r.target_id if d == "outgoing" else r.source_id for d, r in rels})
    rel_ids = [r.id for _, r in rels]

    entity_rows = (
        (await session.execute(select(CGEntity).where(CGEntity.id.in_(neighbor_ids))))
        .scalars()
        .all()
    )
    entities_by_id = {e.id: e for e in entity_rows}
    prov_summary = await get_relationship_provenance_summary(session, rel_ids)

    neighbors: list[NeighborResponse] = []
    for d, r in rels:
        target_entity = entities_by_id.get(r.target_id if d == "outgoing" else r.source_id)
        if target_entity is None:
            continue
        provs, rpaths = prov_summary.get(r.id, ([], []))
        neighbors.append(
            NeighborResponse(
                direction=d,
                relationship=RelationshipEdgeView(
                    id=r.id,
                    type=r.type,  # type: ignore[arg-type]
                    source_id=r.source_id,
                    target_id=r.target_id,
                    inferred=r.inferred,
                    confidence=r.confidence,
                    attributes=r.attributes,
                    providers=provs,
                    retrieval_paths=rpaths,
                ),
                entity=EntitySummary.model_validate(target_entity),
            )
        )

    neighbors.sort(
        key=lambda item: (item.direction, item.relationship.type, item.entity.qualified_name)
    )
    return neighbors


async def traverse_lineage(
    session: AsyncSession,
    root_id: UUID,
    direction: Literal["upstream", "downstream"] = "upstream",
    max_depth: int = 5,
    rel_types: tuple[str, ...] | list[str] | None = None,
) -> tuple[CGEntity | None, list[EntitySummary], list[LineagePath], float]:
    """Traverse multi-hop lineage in PostgreSQL via a cycle-safe recursive CTE."""
    started = time.perf_counter()
    root = await get_entity(session, root_id)
    if root is None:
        return None, [], [], 0.0

    capped_depth = max(1, min(max_depth, HARD_MAX_DEPTH))
    effective_rel_types = list(rel_types) if rel_types else list(DEFAULT_LINEAGE_REL_TYPES)

    # Edge convention in CECG: source_id (dependent) -> target_id (upstream dependency).
    if direction == "upstream":
        join_col = "r.source_id"
        next_col = "r.target_id"
    else:
        join_col = "r.target_id"
        next_col = "r.source_id"

    cte_sql = text(
        f"""
        WITH RECURSIVE lineage_cte AS (
            SELECT
                CAST(:root_id AS uuid) AS node_id,
                0 AS depth,
                ARRAY[CAST(:root_id AS uuid)] AS visited,
                ARRAY[]::uuid[] AS rel_ids,
                ARRAY[]::text[] AS rel_types,
                ARRAY[]::uuid[] AS rel_sources,
                ARRAY[]::uuid[] AS rel_targets,
                ARRAY[]::boolean[] AS rel_inferred,
                ARRAY[]::double precision[] AS rel_confidence
            UNION ALL
            SELECT
                {next_col} AS node_id,
                c.depth + 1 AS depth,
                c.visited || {next_col},
                c.rel_ids || r.id,
                c.rel_types || r.type::text,
                c.rel_sources || r.source_id,
                c.rel_targets || r.target_id,
                c.rel_inferred || r.inferred,
                c.rel_confidence || r.confidence
            FROM lineage_cte c
            JOIN cg_relationships r ON {join_col} = c.node_id
            WHERE c.depth < :max_depth
              AND r.type = ANY(:rel_types)
              AND NOT ({next_col} = ANY(c.visited))
        )
        SELECT
            node_id,
            depth,
            rel_ids,
            rel_types,
            rel_sources,
            rel_targets,
            rel_inferred,
            rel_confidence
        FROM lineage_cte
        WHERE depth > 0
        ORDER BY depth ASC
        LIMIT 2000
        """
    ).bindparams(
        bindparam("root_id", type_=PG_UUID(as_uuid=True)),
        bindparam("rel_types", type_=ARRAY(Text)),
    )

    result_rows = (
        await session.execute(
            cte_sql,
            {
                "root_id": root_id,
                "max_depth": capped_depth,
                "rel_types": effective_rel_types,
            },
        )
    ).all()

    if not result_rows:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return root, [], [], elapsed_ms

    # Collect shortest path per discovered node_id
    best_row_by_node: dict[UUID, object] = {}
    all_entity_ids: set[UUID] = {root.id}
    all_rel_ids: set[UUID] = set()

    for row in result_rows:
        node_id = row[0]
        if node_id not in best_row_by_node:
            best_row_by_node[node_id] = row
        all_entity_ids.add(node_id)
        for rid in row[2]:
            all_rel_ids.add(rid)
        for sid in row[4]:
            all_entity_ids.add(sid)
        for tid in row[5]:
            all_entity_ids.add(tid)

    entity_rows = (
        (await session.execute(select(CGEntity).where(CGEntity.id.in_(all_entity_ids))))
        .scalars()
        .all()
    )
    entities_by_id = {e.id: e for e in entity_rows}
    prov_summary = await get_relationship_provenance_summary(session, list(all_rel_ids))

    nodes: list[EntitySummary] = []
    paths: list[LineagePath] = []
    for node_id, row in best_row_by_node.items():
        target_orm = entities_by_id.get(node_id)
        if target_orm is None:
            continue
        target_summary = EntitySummary.model_validate(target_orm)
        nodes.append(target_summary)

        rel_ids_arr = row[2]
        rel_types_arr = row[3]
        rel_sources_arr = row[4]
        rel_targets_arr = row[5]
        rel_inferred_arr = row[6]
        rel_conf_arr = row[7]

        steps: list[LineageStep] = []
        for idx, rid in enumerate(rel_ids_arr):
            sid = rel_sources_arr[idx]
            tid = rel_targets_arr[idx]
            src_ent = entities_by_id.get(sid)
            tgt_ent = entities_by_id.get(tid)
            provs, rpaths = prov_summary.get(rid, ([], []))
            steps.append(
                LineageStep(
                    depth=idx + 1,
                    relationship_id=rid,
                    relationship_type=rel_types_arr[idx],
                    source_id=sid,
                    source_qualified_name=src_ent.qualified_name if src_ent else str(sid),
                    target_id=tid,
                    target_qualified_name=tgt_ent.qualified_name if tgt_ent else str(tid),
                    inferred=bool(rel_inferred_arr[idx]),
                    confidence=float(rel_conf_arr[idx]),
                    providers=provs,
                    retrieval_paths=rpaths,
                )
            )
        paths.append(
            LineagePath(
                target_entity=target_summary,
                depth=int(row[1]),
                steps=steps,
            )
        )

    nodes.sort(key=lambda e: e.qualified_name)
    paths.sort(key=lambda p: (p.depth, p.target_entity.qualified_name))
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
    return root, nodes, paths, elapsed_ms


async def build_impact_analysis(
    session: AsyncSession,
    root_id: UUID,
    max_depth: int = 5,
) -> ImpactAnalysisResponse | None:
    """Aggregate downstream impacted datasets, metrics, dashboards, and other nodes."""
    root, nodes, _paths, _elapsed = await traverse_lineage(
        session=session,
        root_id=root_id,
        direction="downstream",
        max_depth=max_depth,
        rel_types=IMPACT_REL_TYPES,
    )
    if root is None:
        return None

    datasets: list[EntitySummary] = []
    metrics: list[EntitySummary] = []
    dashboards: list[EntitySummary] = []
    other: list[EntitySummary] = []

    for node in nodes:
        if node.type == "dataset":
            datasets.append(node)
        elif node.type == "business_metric":
            metrics.append(node)
        elif node.type == "dashboard":
            dashboards.append(node)
        else:
            other.append(node)

    return ImpactAnalysisResponse(
        root=EntitySummary.model_validate(root),
        max_depth=max(1, min(max_depth, HARD_MAX_DEPTH)),
        datasets=datasets,
        business_metrics=metrics,
        dashboards=dashboards,
        other=other,
        total_impacted=len(nodes),
    )


async def build_freshness_report(
    session: AsyncSession,
    limit_stale: int = 100,
) -> FreshnessReportResponse:
    """Compute entity freshness breakdown and per-provider latest retrieval timestamps."""
    now = datetime.now(UTC)
    total_entities = int(
        (await session.execute(select(func.count()).select_from(CGEntity))).scalar_one()
    )
    active_entities = int(
        (
            await session.execute(
                select(func.count()).select_from(CGEntity).where(CGEntity.status == "active")
            )
        ).scalar_one()
    )

    all_entities = (
        (
            await session.execute(
                select(CGEntity).order_by(CGEntity.status.desc(), CGEntity.last_seen_at.asc())
            )
        )
        .scalars()
        .all()
    )

    stale_items: list[StaleEntityInfo] = []
    for entity in all_entities:
        ref = entity.last_seen_at or entity.last_synced_at or entity.updated_at
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=UTC)
        age_seconds = (now - ref).total_seconds()
        expired_by = age_seconds - float(entity.stale_after_seconds)
        if entity.status in ("stale", "removed") or expired_by > 0:
            stale_items.append(
                StaleEntityInfo(
                    entity=EntitySummary.model_validate(entity),
                    stale_by_seconds=round(max(0.0, expired_by), 2),
                )
            )

    prov_rows = (
        await session.execute(
            select(
                CGProvenance.provider,
                func.count(CGProvenance.id),
                func.max(CGProvenance.retrieved_at),
            )
            .group_by(CGProvenance.provider)
            .order_by(CGProvenance.provider)
        )
    ).all()
    providers = [
        ProviderFreshnessSummary(
            provider=row[0],
            provenance_count=int(row[1]),
            latest_retrieved_at=row[2],
        )
        for row in prov_rows
    ]

    return FreshnessReportResponse(
        total_entities=total_entities,
        active_entities=active_entities,
        stale_entities=len(stale_items),
        stale_items=stale_items[:limit_stale],
        providers=providers,
    )


async def list_sync_runs(session: AsyncSession, limit: int = 25) -> list[CGSyncRun]:
    """Return most recent context graph synchronization audit records."""
    stmt = select(CGSyncRun).order_by(desc(CGSyncRun.started_at)).limit(limit)
    return list((await session.execute(stmt)).scalars().all())
