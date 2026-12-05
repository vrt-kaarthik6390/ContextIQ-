"""Response provenance inspection endpoint."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.governance.provenance import ResponseProvenanceDetail, get_response_provenance
from app.observability.audit import record_audit_event
from app.security.auth import AuthenticatedUser, require_roles

router = APIRouter(prefix="/responses", tags=["provenance"])


@router.get(
    "/{response_id}/provenance",
    response_model=ResponseProvenanceDetail,
    summary="Fetch full provenance bundle, claims, confidence breakdown, and SQL attempts",
)
async def fetch_response_provenance(
    request: Request,
    response_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> ResponseProvenanceDetail:
    """Return full provenance bundle for a given `response_id`."""
    prov = await get_response_provenance(session, response_id)
    if prov is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Provenance record '{response_id}' not found.",
        )
    if user.role == "viewer" and prov.actor_username not in (user.username, "anonymous"):
        await record_audit_event(
            request.app.state.db_session_factory,
            actor=user.username,
            role=user.role,
            action="permission_denied",
            resource=f"/api/v1/responses/{response_id}/provenance",
            outcome="denied",
            details={"reason": "Viewer cannot inspect another user's provenance bundle"},
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You may inspect provenance only for your own responses.",
        )

    await record_audit_event(
        request.app.state.db_session_factory,
        actor=user.username,
        role=user.role,
        action="provenance_view",
        resource=f"response:{response_id}",
        outcome="success",
    )
    return ResponseProvenanceDetail.model_validate(prov)
