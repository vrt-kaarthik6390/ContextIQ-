"""FastAPI routes for ContextIQ's Canonical Enterprise Context Graph (CECG)."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph.schemas import (
    ContextLineageResponse,
    EntityDetailResponse,
    EntitySearchResponse,
    FreshnessReportResponse,
    ImpactAnalysisResponse,
    NeighborResponse,
    SyncRequest,
    SyncRunResponse,
)
from app.context_graph.service import ContextGraphService
from app.db.session import get_db_session
from app.observability.audit import record_audit_event
from app.security.auth import AuthenticatedUser, require_roles

router = APIRouter(prefix="/context", tags=["context-graph"])


def _get_cg_service(request: Request) -> ContextGraphService:
    svc = getattr(request.app.state, "context_graph_service", None)
    if svc is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Context graph service is not initialized",
        )
    return svc


@router.get("/entities", response_model=EntitySearchResponse)
async def search_context_entities(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
    q: str | None = Query(default=None, description="Name, qualified name, or description query"),
    type: str | None = Query(default=None, description="Entity type filter"),
    status_filter: str | None = Query(default=None, alias="status", description="Status filter"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> EntitySearchResponse:
    """Search canonical entities in PostgreSQL CECG."""
    svc = _get_cg_service(request)
    return await svc.search_entities(
        session=session,
        q=q,
        entity_type=type,
        status=status_filter,
        limit=limit,
        offset=offset,
    )


@router.get("/entities/{entity_id}", response_model=EntityDetailResponse)
async def get_context_entity(
    entity_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> EntityDetailResponse:
    """Retrieve a single canonical entity with full multi-source provenance."""
    svc = _get_cg_service(request)
    detail = await svc.get_entity_detail(session, entity_id)
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entity not found")
    return detail


@router.get("/entities/{entity_id}/neighbors", response_model=list[NeighborResponse])
async def get_entity_neighbors(
    entity_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    rel_types: Annotated[list[str] | None, Query()] = None,
    direction: Literal["both", "outgoing", "incoming"] = Query(default="both"),
) -> list[NeighborResponse]:
    """List 1-hop connected neighbor entities and relationship provenance."""
    svc = _get_cg_service(request)
    neighbors = await svc.get_neighbors(
        session=session,
        entity_id=entity_id,
        rel_types=rel_types,
        direction=direction,
    )
    if neighbors is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entity not found")
    return neighbors


@router.get("/lineage/{entity_id}", response_model=ContextLineageResponse)
async def get_entity_lineage(
    entity_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    direction: Literal["upstream", "downstream"] = Query(default="upstream"),
    max_depth: int = Query(default=5, ge=1, le=10),
    rel_types: Annotated[list[str] | None, Query()] = None,
) -> ContextLineageResponse:
    """Traverse multi-hop upstream or downstream lineage via recursive PostgreSQL CTE."""
    svc = _get_cg_service(request)
    lineage = await svc.get_lineage(
        session=session,
        entity_id=entity_id,
        direction=direction,
        max_depth=max_depth,
        rel_types=rel_types,
    )
    if lineage is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entity not found")
    return lineage


@router.get("/impact/{entity_id}", response_model=ImpactAnalysisResponse)
async def get_entity_impact(
    entity_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
    max_depth: int = Query(default=5, ge=1, le=10),
) -> ImpactAnalysisResponse:
    _ = user
    """Analyze downstream impacted datasets, business metrics, and dashboards."""
    svc = _get_cg_service(request)
    impact = await svc.get_impact(session=session, entity_id=entity_id, max_depth=max_depth)
    if impact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entity not found")
    return impact


@router.post("/sync", response_model=list[SyncRunResponse])
async def sync_context_graph(
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
    payload: Annotated[SyncRequest | None, Body()] = None,
) -> list[SyncRunResponse]:
    """Synchronize registered data sources and/or metadata providers into the CECG."""
    svc = _get_cg_service(request)
    req_payload = payload or SyncRequest()
    try:
        runs = await svc.trigger_sync(req_payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    await record_audit_event(
        request.app.state.db_session_factory,
        actor=user.username,
        role=user.role,
        action="context_sync",
        resource="context_graph",
        outcome="allowed",
        details={"runs": len(runs)},
    )
    return runs


@router.get("/sync-runs", response_model=list[SyncRunResponse])
async def list_context_sync_runs(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
    limit: int = Query(default=25, ge=1, le=100),
) -> list[SyncRunResponse]:
    _ = user
    """Return recent CECG sync execution audit logs."""
    svc = _get_cg_service(request)
    return await svc.list_sync_runs(session=session, limit=limit)


@router.get("/freshness", response_model=FreshnessReportResponse)
async def get_context_freshness(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> FreshnessReportResponse:
    _ = user
    """Report active vs stale entity counts and latest provider sync timestamps."""
    svc = _get_cg_service(request)
    return await svc.get_freshness_report(session)
