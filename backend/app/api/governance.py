"""FastAPI routes for business semantics, approvals, conflicts, and governance validation."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.governance.schemas import (
    ApprovalHistoryResponse,
    CatalogImportRequest,
    CatalogImportResponse,
    ConflictResolveRequest,
    ConflictResponse,
    GlossaryTermCreate,
    GlossaryTermResponse,
    GlossaryTermUpdate,
    GovernanceReport,
    MetricCreate,
    MetricResponse,
    MetricUpdate,
    OwnerCreate,
    OwnerResponse,
    PolicyCreate,
    PolicyResponse,
    StatusTransitionRequest,
    ValidateContextRequest,
)
from app.governance.service import (
    GovernanceNotFoundError,
    GovernanceService,
    InvalidStatusTransitionError,
)
from app.observability.audit import record_audit_event
from app.security.auth import AuthenticatedUser, require_roles

router = APIRouter(prefix="/governance", tags=["governance"])


def _get_service(request: Request) -> GovernanceService:
    svc = getattr(request.app.state, "governance_service", None)
    if svc is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Governance service is not initialized",
        )
    return svc


# --- Owners ---
@router.get("/owners", response_model=list[OwnerResponse])
async def list_owners(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> list[OwnerResponse]:
    """List governance owners and stewards."""
    return await _get_service(request).list_owners(session)


@router.post("/owners", response_model=OwnerResponse, status_code=status.HTTP_201_CREATED)
async def create_or_update_owner(
    payload: OwnerCreate,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> OwnerResponse:
    """Create or update an owner team or steward."""
    return await _get_service(request).upsert_owner(session, payload)


# --- Glossary ---
@router.get("/glossary", response_model=list[GlossaryTermResponse])
async def list_glossary_terms(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
    q: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
) -> list[GlossaryTermResponse]:
    """List governed business glossary terms."""
    return await _get_service(request).list_glossary_terms(session, q=q, status=status_filter)


@router.post("/glossary", response_model=GlossaryTermResponse, status_code=status.HTTP_201_CREATED)
async def create_glossary_term(
    payload: GlossaryTermCreate,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> GlossaryTermResponse:
    """Create a governed business glossary term."""
    try:
        return await _get_service(request).create_glossary_term(session, payload)
    except InvalidStatusTransitionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.patch("/glossary/{term_id}", response_model=GlossaryTermResponse)
async def update_glossary_term(
    term_id: UUID,
    payload: GlossaryTermUpdate,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> GlossaryTermResponse:
    """Update a glossary term locally without being clobbered by future catalog imports."""
    try:
        return await _get_service(request).update_glossary_term(session, term_id, payload)
    except GovernanceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/glossary/{term_id}/transition", response_model=GlossaryTermResponse)
async def transition_glossary_term_status(
    term_id: UUID,
    payload: StatusTransitionRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> GlossaryTermResponse:
    await record_audit_event(
        request.app.state.db_session_factory,
        actor=user.username,
        role=user.role,
        action="governance_transition",
        resource=f"glossary:{term_id}",
        outcome="allowed",
        details={"target_status": getattr(payload, "target_status", None)},
    )
    """Transition a glossary term status and record approval history."""
    try:
        return await _get_service(request).transition_glossary_status(session, term_id, payload)
    except GovernanceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidStatusTransitionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.get("/glossary/{term_id}/history", response_model=list[ApprovalHistoryResponse])
async def get_glossary_history(
    term_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> list[ApprovalHistoryResponse]:
    """List approval state history for a glossary term."""
    return await _get_service(request).list_approval_history(session, "glossary_term", term_id)


# --- Metrics ---
@router.get("/metrics", response_model=list[MetricResponse])
async def list_metrics(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
    q: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    domain: str | None = Query(default=None),
) -> list[MetricResponse]:
    """List governed business metrics."""
    return await _get_service(request).list_metrics(
        session, q=q, status=status_filter, domain=domain
    )


@router.post("/metrics", response_model=MetricResponse, status_code=status.HTTP_201_CREATED)
async def create_metric(
    payload: MetricCreate,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> MetricResponse:
    """Create a governed business metric with source lineage and glossary links."""
    try:
        return await _get_service(request).create_metric(session, payload)
    except InvalidStatusTransitionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.get("/metrics/{metric_id}", response_model=MetricResponse)
async def get_metric(
    metric_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> MetricResponse:
    """Retrieve a governed metric by UUID."""
    try:
        return await _get_service(request).get_metric(session, metric_id)
    except GovernanceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.patch("/metrics/{metric_id}", response_model=MetricResponse)
async def update_metric(
    metric_id: UUID,
    payload: MetricUpdate,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> MetricResponse:
    """Update a governed metric locally."""
    try:
        return await _get_service(request).update_metric(session, metric_id, payload)
    except GovernanceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/metrics/{metric_id}/transition", response_model=MetricResponse)
async def transition_metric_status(
    metric_id: UUID,
    payload: StatusTransitionRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> MetricResponse:
    await record_audit_event(
        request.app.state.db_session_factory,
        actor=user.username,
        role=user.role,
        action="governance_transition",
        resource=f"metric:{metric_id}",
        outcome="allowed",
        details={"target_status": getattr(payload, "target_status", None)},
    )
    """Transition metric approval status (rejects approval without owner or sources)."""
    try:
        return await _get_service(request).transition_metric_status(session, metric_id, payload)
    except GovernanceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidStatusTransitionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.get("/metrics/{metric_id}/history", response_model=list[ApprovalHistoryResponse])
async def get_metric_history(
    metric_id: UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> list[ApprovalHistoryResponse]:
    """List approval history for a metric."""
    return await _get_service(request).list_approval_history(session, "metric", metric_id)


# --- Policies ---
@router.get("/policies", response_model=list[PolicyResponse])
async def list_policies(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> list[PolicyResponse]:
    """List data sensitivity and governance policies."""
    return await _get_service(request).list_policies(session)


@router.post("/policies", response_model=PolicyResponse, status_code=status.HTTP_201_CREATED)
async def create_or_update_policy(
    payload: PolicyCreate,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> PolicyResponse:
    """Create or update a sensitivity policy and link GOVERNED_BY edges."""
    return await _get_service(request).upsert_policy(session, payload)


# --- Conflicts ---
@router.get("/conflicts", response_model=list[ConflictResponse])
async def list_conflicts(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
    status_filter: str | None = Query(default=None, alias="status"),
    conflict_type: str | None = Query(default=None),
) -> list[ConflictResponse]:
    """List detected definition, provider, deprecation, owner, and staleness conflicts."""
    return await _get_service(request).list_conflicts(
        session, status=status_filter, conflict_type=conflict_type
    )


@router.post("/conflicts/detect", response_model=list[ConflictResponse])
async def detect_conflicts(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> list[ConflictResponse]:
    """Trigger deterministic conflict detection across all governed context."""
    return await _get_service(request).scan_conflicts(session)


@router.post("/conflicts/{conflict_id}/resolve", response_model=ConflictResponse)
async def resolve_conflict(
    conflict_id: UUID,
    payload: ConflictResolveRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> ConflictResponse:
    await record_audit_event(
        request.app.state.db_session_factory,
        actor=user.username,
        role=user.role,
        action="conflict_resolved",
        resource=f"conflict:{conflict_id}",
        outcome="allowed",
    )
    """Resolve or accept a governance conflict."""
    try:
        return await _get_service(request).resolve_conflict(session, conflict_id, payload)
    except GovernanceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


# --- Validation & Catalog Import ---
@router.post("/validate", response_model=GovernanceReport)
async def validate_context_endpoint(
    payload: ValidateContextRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> GovernanceReport:
    """Validate context authority, warnings, conflicts, and PII policies deterministically."""
    return await _get_service(request).validate_entities(
        session, payload.entities, include_pii_scan=payload.include_pii_scan
    )


@router.post("/import", response_model=CatalogImportResponse)
async def import_from_catalog(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    _user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
    payload: Annotated[CatalogImportRequest | None, Body()] = None,
) -> CatalogImportResponse:
    """Import glossary terms, owners, and PII tags without clobbering local edits."""
    req = payload or CatalogImportRequest()
    try:
        return await _get_service(request).import_from_provider(
            session, provider_id=req.provider_id
        )
    except GovernanceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
