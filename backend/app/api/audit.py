"""Admin-only audit log query endpoint and user_source_access rule management API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db_session
from app.observability.audit import AuditLogRecord, list_audit_events, record_audit_event
from app.security.auth import AuthenticatedUser, require_roles
from app.security.models import SourceAccessRuleCreate, SourceAccessRuleResponse, UserSourceAccess

router = APIRouter(tags=["security-audit"])


@router.get("/audit", response_model=list[AuditLogRecord], summary="Query append-only audit log")
async def get_audit_logs(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
    actor: Annotated[str | None, Query()] = None,
    action: Annotated[str | None, Query()] = None,
    outcome: Annotated[str | None, Query()] = None,
    from_ts: Annotated[datetime | None, Query()] = None,
    to_ts: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AuditLogRecord]:
    """Return filtered append-only audit trail rows (admin only)."""
    rows = await list_audit_events(
        session,
        actor=actor,
        action=action,
        outcome=outcome,
        from_ts=from_ts,
        to_ts=to_ts,
        limit=limit,
        offset=offset,
    )
    await record_audit_event(
        request.app.state.db_session_factory,
        actor=user.username,
        role=user.role,
        action="audit_view",
        resource="/api/v1/audit",
        outcome="success",
        details={"returned": len(rows)},
    )
    return rows


@router.get(
    "/security/access-rules",
    response_model=list[SourceAccessRuleResponse],
    summary="List user and role data-source access rules",
)
async def list_access_rules(
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> list[SourceAccessRuleResponse]:
    """List persisted user_source_access allow/deny rules (admin only)."""
    rows = list((await session.scalars(select(UserSourceAccess))).all())
    return [SourceAccessRuleResponse.model_validate(r) for r in rows]


@router.post(
    "/security/access-rules",
    response_model=SourceAccessRuleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a user or role data-source access rule",
)
async def create_access_rule(
    request: Request,
    payload: SourceAccessRuleCreate,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> SourceAccessRuleResponse:
    """Persist a user/role schema/table/column allow or deny rule (admin only)."""
    rule = UserSourceAccess(
        subject_type=payload.subject_type,
        subject_value=payload.subject_value,
        data_source_id=payload.data_source_id,
        schema_name=payload.schema_name.lower() if payload.schema_name else "*",
        table_name=payload.table_name.lower() if payload.table_name else "*",
        column_name=payload.column_name.lower() if payload.column_name else "*",
        effect=payload.effect,
        allow_pii=payload.allow_pii,
    )
    session.add(rule)
    await session.commit()
    await session.refresh(rule)
    await record_audit_event(
        request.app.state.db_session_factory,
        actor=user.username,
        role=user.role,
        action="config_change",
        resource=f"user_source_access:{rule.id}",
        outcome="success",
        details={
            "subject": f"{rule.subject_type}:{rule.subject_value}",
            "target": f"{rule.schema_name}.{rule.table_name}.{rule.column_name}",
            "effect": rule.effect,
            "allow_pii": rule.allow_pii,
        },
    )
    return SourceAccessRuleResponse.model_validate(rule)


@router.delete(
    "/security/access-rules/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a source access rule",
)
async def delete_access_rule(
    request: Request,
    rule_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> None:
    """Remove an existing access rule (admin only)."""
    rule = await session.get(UserSourceAccess, rule_id)
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Rule not found")
    await session.delete(rule)
    await session.commit()
    await record_audit_event(
        request.app.state.db_session_factory,
        actor=user.username,
        role=user.role,
        action="config_change",
        resource=f"user_source_access:{rule_id}",
        outcome="success",
        details={"deleted": True},
    )
