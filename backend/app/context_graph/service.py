"""Facade service combining CECG queries and multi-source sync operations."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph import repository
from app.context_graph.ingestion.sync import GraphSyncService
from app.context_graph.schemas import (
    ContextLineageResponse,
    EntityDetailResponse,
    EntitySearchResponse,
    EntitySummary,
    FreshnessReportResponse,
    ImpactAnalysisResponse,
    NeighborResponse,
    ProvenanceResponse,
    SyncRequest,
    SyncRunResponse,
)


class ContextGraphService:
    """High-level orchestration API for ContextIQ's Enterprise Context Graph."""

    def __init__(self, sync_service: GraphSyncService) -> None:
        self.sync_service = sync_service

    async def search_entities(
        self,
        session: AsyncSession,
        q: str | None = None,
        entity_type: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> EntitySearchResponse:
        """Search CECG entities and return paginated summaries."""
        rows, total = await repository.search_entities(
            session, q=q, entity_type=entity_type, status=status, limit=limit, offset=offset
        )
        return EntitySearchResponse(
            items=[EntitySummary.model_validate(r) for r in rows],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def get_entity_detail(
        self, session: AsyncSession, entity_id: UUID
    ) -> EntityDetailResponse | None:
        """Return full entity metadata together with all multi-source provenance rows."""
        entity = await repository.get_entity(session, entity_id)
        if entity is None:
            return None
        prov = await repository.get_provenance_for_object(session, "entity", entity.id)
        summary = EntitySummary.model_validate(entity)
        return EntityDetailResponse(
            **summary.model_dump(),
            provenance=[ProvenanceResponse.model_validate(p) for p in prov],
        )

    async def get_neighbors(
        self,
        session: AsyncSession,
        entity_id: UUID,
        rel_types: list[str] | None = None,
        direction: Literal["both", "outgoing", "incoming"] = "both",
    ) -> list[NeighborResponse] | None:
        """Return 1-hop graph neighbors or None if entity does not exist."""
        entity = await repository.get_entity(session, entity_id)
        if entity is None:
            return None
        return await repository.get_neighbors(
            session, entity_id=entity_id, rel_types=rel_types, direction=direction
        )

    async def get_lineage(
        self,
        session: AsyncSession,
        entity_id: UUID,
        direction: Literal["upstream", "downstream"] = "upstream",
        max_depth: int = 5,
        rel_types: list[str] | None = None,
    ) -> ContextLineageResponse | None:
        """Execute multi-hop recursive CTE lineage traversal."""
        root, nodes, paths, elapsed_ms = await repository.traverse_lineage(
            session=session,
            root_id=entity_id,
            direction=direction,
            max_depth=max_depth,
            rel_types=rel_types,
        )
        if root is None:
            return None
        capped_depth = max(1, min(max_depth, repository.HARD_MAX_DEPTH))
        return ContextLineageResponse(
            root=EntitySummary.model_validate(root),
            direction=direction,
            max_depth=capped_depth,
            elapsed_ms=elapsed_ms,
            nodes=nodes,
            paths=paths,
        )

    async def get_impact(
        self,
        session: AsyncSession,
        entity_id: UUID,
        max_depth: int = 5,
    ) -> ImpactAnalysisResponse | None:
        """Compute downstream impact summary grouped by asset category."""
        return await repository.build_impact_analysis(
            session=session, root_id=entity_id, max_depth=max_depth
        )

    async def get_freshness_report(self, session: AsyncSession) -> FreshnessReportResponse:
        """Return entity freshness breakdown and provider sync timestamps."""
        return await repository.build_freshness_report(session)

    async def list_sync_runs(self, session: AsyncSession, limit: int = 25) -> list[SyncRunResponse]:
        """List recent CECG synchronization runs."""
        rows = await repository.list_sync_runs(session, limit=limit)
        return [SyncRunResponse.model_validate(r) for r in rows]

    async def trigger_sync(self, payload: SyncRequest) -> list[SyncRunResponse]:
        """Synchronize specific data source/metadata provider or all active targets."""
        if payload.data_source_id is not None and payload.metadata_provider_id is not None:
            r1 = await self.sync_service.sync_data_source(
                payload.data_source_id, stale_after_seconds=payload.stale_after_seconds
            )
            r2 = await self.sync_service.sync_metadata_provider(
                payload.metadata_provider_id, stale_after_seconds=payload.stale_after_seconds
            )
            return [SyncRunResponse.model_validate(r1), SyncRunResponse.model_validate(r2)]
        if payload.data_source_id is not None:
            run = await self.sync_service.sync_data_source(
                payload.data_source_id, stale_after_seconds=payload.stale_after_seconds
            )
            return [SyncRunResponse.model_validate(run)]
        if payload.metadata_provider_id is not None:
            run = await self.sync_service.sync_metadata_provider(
                payload.metadata_provider_id, stale_after_seconds=payload.stale_after_seconds
            )
            return [SyncRunResponse.model_validate(run)]
        runs = await self.sync_service.sync_all(stale_after_seconds=payload.stale_after_seconds)
        return [SyncRunResponse.model_validate(r) for r in runs]
