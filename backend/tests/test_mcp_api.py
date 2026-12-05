"""API tests for /api/v1/mcp/servers, tool discovery, admin guard, and allowlist."""

from __future__ import annotations

import os
import socket
import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlparse

import httpx
import pytest

from app.core.config import Settings, get_settings
from app.main import create_app
from tests.auth_helpers import auth_headers


def _is_tcp_reachable(database_url: str, timeout: float = 1.0) -> bool:
    parsed = urlparse(database_url.replace("postgresql+asyncpg://", "postgresql://"))
    host = parsed.hostname or "localhost"
    port = parsed.port or 5432
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


@asynccontextmanager
async def _api_client() -> AsyncIterator[tuple[httpx.AsyncClient, object]]:
    db_url = os.getenv("DATABASE_URL") or get_settings().DATABASE_URL
    if not _is_tcp_reachable(db_url):
        pytest.skip("ContextIQ app PostgreSQL is not reachable")

    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL=db_url)
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=auth_headers(app)
        ) as client:
            yield client, app


async def test_mcp_server_crud_discovery_and_permission_guards() -> None:
    """Register mock stdio MCP server, test, list tools, and enforce admin + allowlist."""
    name = f"mock-mcp-api-{uuid.uuid4().hex[:8]}"
    secret_token = "mcp-api-secret-xyz"
    async with _api_client() as (client, app):
        create_res = await client.post(
            "/api/v1/mcp/servers",
            json={
                "name": name,
                "transport": "stdio",
                "command": sys.executable,
                "args": ["-m", "tests.fixtures.mock_mcp_server"],
                "auth_type": "bearer",
                "auth_token": secret_token,
                "timeout_seconds": 8.0,
                "enabled": True,
                "allowed_tools": ["search_metadata", "get_entity_details"],
            },
        )
        assert create_res.status_code == 201
        assert secret_token not in create_res.text
        assert "encrypted_credentials" not in create_res.text
        server_id = create_res.json()["id"]

        try:
            list_res = await client.get("/api/v1/mcp/servers")
            assert list_res.status_code == 200
            assert secret_token not in list_res.text

            test_res = await client.post(f"/api/v1/mcp/servers/{server_id}/test")
            assert test_res.status_code == 200
            assert test_res.json()["ok"] is True
            assert test_res.json()["tool_count"] >= 5

            tools_res = await client.get(f"/api/v1/mcp/servers/{server_id}/tools")
            assert tools_res.status_code == 200
            tools_by_name = {t["name"]: t for t in tools_res.json()}
            assert tools_by_name["search_metadata"]["allowed"] is True
            assert tools_by_name["create_entity"]["allowed"] is False
            assert tools_by_name["malformed_tool"]["allowed"] is False

            # Non-admin role (analyst) -> 403
            no_admin = await client.post(
                f"/api/v1/mcp/servers/{server_id}/tools/search_metadata/invoke",
                headers=auth_headers(app, username="analyst", role="analyst"),
                json={"arguments": {"query": "monthly_active_users"}},
            )
            assert no_admin.status_code == 403

            # Admin + allowlisted tool -> 200
            ok_invoke = await client.post(
                f"/api/v1/mcp/servers/{server_id}/tools/search_metadata/invoke",
                json={"arguments": {"query": "monthly_active_users"}},
            )
            assert ok_invoke.status_code == 200
            assert ok_invoke.json()["data"]["total"] == 1

            # Admin + non-allowlisted tool -> 403
            denied_invoke = await client.post(
                f"/api/v1/mcp/servers/{server_id}/tools/malformed_tool/invoke",
                json={"arguments": {}},
            )
            assert denied_invoke.status_code == 403

            # Admin + write tool -> 403
            write_invoke = await client.post(
                f"/api/v1/mcp/servers/{server_id}/tools/create_entity/invoke",
                json={"arguments": {"name": "hack"}},
            )
            assert write_invoke.status_code == 403
        finally:
            del_res = await client.delete(f"/api/v1/mcp/servers/{server_id}")
            assert del_res.status_code == 204
