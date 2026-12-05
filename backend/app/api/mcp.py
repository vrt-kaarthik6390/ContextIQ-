"""API endpoints for MCP server registration, tool discovery, and allowlisted invocation."""

from __future__ import annotations

import json
from typing import Annotated, Any
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.connection.secrets import SecretsCipher, SecretsError
from app.db.session import get_db_session
from app.mcp.client_manager import McpClientManager
from app.mcp.exceptions import McpConnectionError, McpPermissionDenied, McpToolError
from app.mcp.models import (
    McpServer,
    McpServerCreate,
    McpServerResponse,
    McpServerRuntimeConfig,
    McpServerTestResult,
    McpToolInfo,
    ToolResult,
)
from app.observability.audit import record_audit_event
from app.security.auth import AuthenticatedUser, require_roles

logger = structlog.get_logger("contextiq.mcp.api")
router = APIRouter(prefix="/mcp", tags=["mcp"])
DbSession = Annotated[AsyncSession, Depends(get_db_session)]


class ToolInvokeRequest(BaseModel):
    """Arguments payload for invoking an MCP tool."""

    arguments: dict[str, Any] = Field(default_factory=dict)


def _get_manager(request: Request) -> McpClientManager:
    return request.app.state.mcp_client_manager


def _get_cipher(request: Request) -> SecretsCipher:
    return request.app.state.secrets_cipher


def _to_runtime_config(row: McpServer, cipher: SecretsCipher) -> McpServerRuntimeConfig:
    auth_token: str | None = None
    headers: dict[str, str] = {}
    env: dict[str, str] = {}
    if row.encrypted_credentials:
        decrypted = cipher.decrypt(row.encrypted_credentials)
        secret_obj = json.loads(decrypted)
        auth_token = secret_obj.get("auth_token")
        headers = dict(secret_obj.get("headers") or {})
        env = dict(secret_obj.get("env") or {})

    return McpServerRuntimeConfig(
        id=str(row.id),
        name=row.name,
        transport=row.transport,  # type: ignore[arg-type]
        command=row.command,
        args=list(row.args or []),
        url=row.url,
        auth_type=row.auth_type,  # type: ignore[arg-type]
        auth_token=auth_token,
        headers=headers,
        env=env,
        timeout_seconds=row.timeout_seconds,
        enabled=row.enabled,
        allowed_tools=list(row.allowed_tools or []),
        denied_tools=list(row.denied_tools or []),
    )


async def _get_server_or_404(server_id: UUID, session: AsyncSession) -> McpServer:
    row = await session.get(McpServer, server_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MCP server not found",
        )
    return row


@router.post(
    "/servers",
    response_model=McpServerResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register an MCP server",
)
async def create_mcp_server(
    payload: McpServerCreate,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> McpServerResponse:
    _ = user
    """Validate transport config, encrypt credentials, and persist an MCP server."""
    if payload.transport == "stdio" and not payload.command:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="stdio MCP servers require 'command'",
        )
    if payload.transport in ("sse", "streamable_http") and not payload.url:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{payload.transport} MCP servers require 'url'",
        )

    existing = await session.scalar(select(McpServer).where(McpServer.name == payload.name))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"MCP server '{payload.name}' already exists",
        )

    encrypted_credentials: str | None = None
    if payload.auth_token or payload.headers or payload.env:
        cipher = _get_cipher(request)
        secret_blob = json.dumps(
            {
                "auth_token": payload.auth_token,
                "headers": payload.headers,
                "env": payload.env,
            }
        )
        try:
            encrypted_credentials = cipher.encrypt(secret_blob)
        except SecretsError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=str(exc),
            ) from exc

    row = McpServer(
        name=payload.name,
        transport=payload.transport,
        command=payload.command,
        args=payload.args,
        url=payload.url,
        auth_type=payload.auth_type,
        encrypted_credentials=encrypted_credentials,
        timeout_seconds=payload.timeout_seconds,
        enabled=payload.enabled,
        allowed_tools=payload.allowed_tools,
        denied_tools=payload.denied_tools,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    logger.info("mcp_server_created", server_id=str(row.id), name=row.name, transport=row.transport)
    return McpServerResponse.model_validate(row)


@router.get("/servers", response_model=list[McpServerResponse], summary="List MCP servers")
async def list_mcp_servers(
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> list[McpServerResponse]:
    _ = user
    """List registered MCP servers without exposing encrypted credentials."""
    rows = (await session.scalars(select(McpServer).order_by(McpServer.created_at))).all()
    return [McpServerResponse.model_validate(r) for r in rows]


@router.get(
    "/servers/{server_id}",
    response_model=McpServerResponse,
    summary="Get an MCP server configuration",
)
async def get_mcp_server(
    server_id: UUID,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> McpServerResponse:
    _ = user
    """Retrieve a single MCP server configuration without credentials."""
    row = await _get_server_or_404(server_id, session)
    return McpServerResponse.model_validate(row)


@router.delete(
    "/servers/{server_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an MCP server configuration",
)
async def delete_mcp_server(
    server_id: UUID,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> Response:
    _ = user
    """Disconnect any open MCP session and delete the server record."""
    row = await _get_server_or_404(server_id, session)
    await _get_manager(request).disconnect(str(server_id))
    await session.delete(row)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/servers/{server_id}/test",
    response_model=McpServerTestResult,
    summary="Test connectivity and handshake for an MCP server",
)
async def test_mcp_server(
    server_id: UUID,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> McpServerTestResult:
    _ = user
    """Verify MCP connection initialization and tool discovery."""
    row = await _get_server_or_404(server_id, session)
    cfg = _to_runtime_config(row, _get_cipher(request))
    try:
        return await _get_manager(request).test_connection(cfg)
    except McpConnectionError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


@router.get(
    "/servers/{server_id}/tools",
    response_model=list[McpToolInfo],
    summary="List tools discovered on an MCP server",
)
async def list_mcp_server_tools(
    server_id: UUID,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
    refresh: bool = False,
) -> list[McpToolInfo]:
    _ = user
    """List discovered MCP tools and whether each tool is currently allowlisted."""
    row = await _get_server_or_404(server_id, session)
    cfg = _to_runtime_config(row, _get_cipher(request))
    try:
        return await _get_manager(request).list_tools(cfg, force_refresh=refresh)
    except McpConnectionError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


@router.post(
    "/servers/{server_id}/tools/{tool_name}/invoke",
    response_model=ToolResult,
    summary="Invoke an allowlisted read-only MCP tool (admin guard)",
)
async def invoke_mcp_server_tool(
    server_id: UUID,
    tool_name: str,
    payload: ToolInvokeRequest,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> ToolResult:
    """Invoke a permitted MCP tool enforcing admin role guard and allowlist."""
    row = await _get_server_or_404(server_id, session)
    cfg = _to_runtime_config(row, _get_cipher(request))
    try:
        res = await _get_manager(request).invoke_tool(
            config=cfg,
            tool_name=tool_name,
            arguments=payload.arguments,
        )
        await record_audit_event(
            request.app.state.db_session_factory,
            actor=user.username,
            role=user.role,
            action="mcp_tool_invoke",
            resource=f"mcp:{row.name}/{tool_name}",
            outcome="allowed",
        )
        return res
    except McpPermissionDenied as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except McpToolError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except McpConnectionError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
