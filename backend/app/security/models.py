"""SQLAlchemy ORM models and Pydantic schemas for authentication and source access."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

UserRole = Literal["admin", "analyst", "viewer"]


class AppUser(Base):
    """Local user account (used when OIDC is off and APP_ENV=development)."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('admin', 'analyst', 'viewer')", name="users_role_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    username: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="viewer")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    allow_pii_break_glass: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class UserSourceAccess(Base):
    """Fine-grained schema, table, and column allow/deny rule per user or role."""

    __tablename__ = "user_source_access"
    __table_args__ = (
        CheckConstraint("subject_type IN ('user', 'role')", name="usa_subject_type_valid"),
        CheckConstraint("effect IN ('allow', 'deny')", name="usa_effect_valid"),
        Index("ix_user_source_access_subject", "subject_type", "subject_value"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    subject_type: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_value: Mapped[str] = mapped_column(String(120), nullable=False)
    data_source_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("data_sources.id", ondelete="CASCADE"),
        nullable=True,
    )
    schema_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    table_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    column_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    effect: Mapped[str] = mapped_column(String(16), nullable=False, default="allow")
    allow_pii: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class SourceAccessRuleCreate(BaseModel):
    """Request schema for creating a user_source_access rule."""

    subject_type: Literal["user", "role"]
    subject_value: str = Field(..., min_length=1, max_length=120)
    data_source_id: uuid.UUID | None = None
    schema_name: str | None = Field(default=None, max_length=128)
    table_name: str | None = Field(default=None, max_length=128)
    column_name: str | None = Field(default=None, max_length=128)
    effect: Literal["allow", "deny"] = "allow"
    allow_pii: bool = False


class SourceAccessRuleResponse(BaseModel):
    """Serialized user_source_access rule."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    subject_type: str
    subject_value: str
    data_source_id: uuid.UUID | None
    schema_name: str | None
    table_name: str | None
    column_name: str | None
    effect: str
    allow_pii: bool
    created_at: datetime
