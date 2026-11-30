"""SQLAlchemy ORM model and Pydantic v2 schemas for MCP servers and tool results."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Boolean, DateTime, Float, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

McpTransport = Literal["stdio", "sse", "streamable_http"]
McpAuthType = Literal["none", "bearer", "headers"]


class McpServer(Base):
    """Persisted configuration for an external or local MCP server."""

    __tablename__ = "mcp_servers"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    transport: Mapped[str] = mapped_column(String(32), nullable=False)
    command: Mapped[str | None] = mapped_column(String(512), nullable=True)
    args: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    auth_type: Mapped[str] = mapped_column(String(32), nullable=False, default="none")
    encrypted_credentials: Mapped[str | None] = mapped_column(Text, nullable=True)
    timeout_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=15.0)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    allowed_tools: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    denied_tools: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class McpServerCreate(BaseModel):
    """API request payload to register an MCP server."""

    name: str = Field(min_length=1, max_length=120)
    transport: McpTransport
    command: str | None = Field(default=None, max_length=512)
    args: list[str] = Field(default_factory=list)
    url: str | None = Field(default=None, max_length=512)
    auth_type: McpAuthType = "none"
    auth_token: str | None = Field(default=None, repr=False)
    headers: dict[str, str] = Field(default_factory=dict, repr=False)
    env: dict[str, str] = Field(default_factory=dict, repr=False)
    timeout_seconds: float = Field(default=15.0, gt=0.1, le=120.0)
    enabled: bool = True
    allowed_tools: list[str] = Field(default_factory=list)
    denied_tools: list[str] = Field(default_factory=list)


class McpServerResponse(BaseModel):
    """Public MCP server metadata (never exposes tokens, headers, or env secrets)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    transport: McpTransport
    command: str | None
    args: list[str]
    url: str | None
    auth_type: McpAuthType
    timeout_seconds: float
    enabled: bool
    allowed_tools: list[str]
    denied_tools: list[str]
    created_at: datetime
    updated_at: datetime


class McpServerRuntimeConfig(BaseModel):
    """Runtime MCP server connection config passed to McpClientManager."""

    id: str
    name: str
    transport: McpTransport
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    url: str | None = None
    auth_type: McpAuthType = "none"
    auth_token: str | None = Field(default=None, repr=False)
    headers: dict[str, str] = Field(default_factory=dict, repr=False)
    env: dict[str, str] = Field(default_factory=dict, repr=False)
    timeout_seconds: float = Field(default=15.0, gt=0.05)
    enabled: bool = True
    allowed_tools: list[str] = Field(default_factory=list)
    denied_tools: list[str] = Field(default_factory=list)


class McpToolInfo(BaseModel):
    """Discovered tool metadata from an MCP server."""

    name: str
    description: str | None = None
    input_schema: dict[str, Any] = Field(default_factory=dict)
    allowed: bool = False


class ToolResult(BaseModel):
    """Generic typed result returned for non-metadata or raw MCP tool calls."""

    server_name: str
    tool_name: str
    is_error: bool = False
    text: str = ""
    data: Any | None = None
    raw: dict[str, Any] = Field(default_factory=dict)
    elapsed_ms: float
    invoked_at: datetime


class McpServerTestResult(BaseModel):
    """Health and capability probe result for a configured MCP server."""

    ok: bool
    server_name: str
    transport: McpTransport
    latency_ms: float
    tool_count: int = 0
    server_info: dict[str, Any] = Field(default_factory=dict)
    detail: str | None = None
