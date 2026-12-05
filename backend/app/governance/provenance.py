"""Persisted response provenance tracking & retrieval helpers."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, Float, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ResponseProvenance(Base):
    """Persisted Phase 9 provenance bundle linked to each assistant response."""

    __tablename__ = "response_provenance"

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    session_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("chat_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("chat_messages.id", ondelete="SET NULL"),
        nullable=True,
    )
    actor_username: Mapped[str] = mapped_column(String(160), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    confidence_breakdown: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    evidence_items: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    claims: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    tools_called: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    sql_attempts: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    validation_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    data_source_used: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class ResponseProvenanceDetail(BaseModel):
    """Full provenance record returned by GET /api/v1/responses/{response_id}/provenance."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    session_id: uuid.UUID
    message_id: uuid.UUID | None
    actor_username: str
    actor_role: str
    question: str
    status: str
    confidence: float | None
    confidence_breakdown: dict[str, Any] | None
    evidence_items: list[dict[str, Any]] = Field(default_factory=list)
    claims: list[dict[str, Any]] = Field(default_factory=list)
    tools_called: list[str] = Field(default_factory=list)
    sql_attempts: list[dict[str, Any]] = Field(default_factory=list)
    validation_result: dict[str, Any] | None = None
    data_source_used: dict[str, Any] | None = None
    created_at: datetime


async def get_response_provenance(
    session: AsyncSession,
    response_id: uuid.UUID,
) -> ResponseProvenance | None:
    """Fetch persisted provenance bundle by `response_id`."""
    return await session.get(ResponseProvenance, response_id)
