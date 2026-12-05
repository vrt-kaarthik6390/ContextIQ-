"""Append-only audit logging model, writer, and admin query helpers."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import structlog
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, Index, String, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.security.pii import redact_pii_text

AuditAction = str
AuditOutcome = str

_SECRET_KEY_TOKENS = (
    "password",
    "secret",
    "token",
    "api_key",
    "authorization",
    "encrypted",
    "rows",
)


class AuditLog(Base):
    """Append-only security & operational audit trail (UPDATE/DELETE blocked via DB trigger)."""

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_timestamp", "timestamp"),
        Index("ix_audit_log_actor_action", "actor", "action"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
    )
    actor: Mapped[str] = mapped_column(String(160), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    resource: Mapped[str] = mapped_column(String(255), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class AuditLogRecord(BaseModel):
    """Serialized audit log entry returned by GET /api/v1/audit."""

    id: uuid.UUID
    timestamp: datetime
    actor: str
    role: str
    action: str
    resource: str
    outcome: str
    request_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


def _sanitize_details(details: dict[str, Any] | None) -> dict[str, Any]:
    """Strip secret/PII keys and redact any PII strings from audit metadata."""
    if not details:
        return {}
    cleaned: dict[str, Any] = {}
    for k, v in details.items():
        k_low = str(k).lower()
        if any(tok in k_low for tok in _SECRET_KEY_TOKENS):
            cleaned[k] = "[REDACTED]"
        elif isinstance(v, str):
            cleaned[k] = redact_pii_text(v)[:500]
        elif isinstance(v, list):
            cleaned[k] = [redact_pii_text(str(x))[:200] for x in v[:25]]
        elif isinstance(v, (int, float, bool)) or v is None:
            cleaned[k] = v
        elif isinstance(v, dict):
            cleaned[k] = _sanitize_details(v)
        else:
            cleaned[k] = redact_pii_text(str(v))[:200]
    return cleaned


async def record_audit_event(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    actor: str,
    role: str,
    action: AuditAction,
    resource: str,
    outcome: AuditOutcome,
    details: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> uuid.UUID:
    """Persist one append-only audit record in its own committed transaction."""
    rid = request_id or structlog.contextvars.get_contextvars().get("request_id")
    entry = AuditLog(
        actor=actor[:160],
        role=role[:32],
        action=action[:64],
        resource=redact_pii_text(resource)[:255],
        outcome=outcome[:32],
        request_id=str(rid)[:128] if rid else None,
        details=_sanitize_details(details),
    )
    async with session_factory() as sess:
        sess.add(entry)
        await sess.commit()
        return entry.id


async def list_audit_events(
    session: AsyncSession,
    *,
    actor: str | None = None,
    action: str | None = None,
    outcome: str | None = None,
    from_ts: datetime | None = None,
    to_ts: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[AuditLogRecord]:
    """Query filtered append-only audit log rows with pagination."""
    stmt = select(AuditLog)
    if actor:
        stmt = stmt.where(AuditLog.actor == actor)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if outcome:
        stmt = stmt.where(AuditLog.outcome == outcome)
    if from_ts is not None:
        stmt = stmt.where(AuditLog.timestamp >= from_ts)
    if to_ts is not None:
        stmt = stmt.where(AuditLog.timestamp <= to_ts)

    stmt = (
        stmt.order_by(AuditLog.timestamp.desc())
        .limit(max(1, min(limit, 500)))
        .offset(max(0, offset))
    )
    rows = list((await session.scalars(stmt)).all())
    return [
        AuditLogRecord(
            id=r.id,
            timestamp=r.timestamp,
            actor=r.actor,
            role=r.role,
            action=r.action,
            resource=r.resource,
            outcome=r.outcome,
            request_id=r.request_id,
            details=dict(r.details or {}),
        )
        for r in rows
    ]
