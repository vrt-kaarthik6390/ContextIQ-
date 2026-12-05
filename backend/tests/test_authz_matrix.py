"""Role-based Authorization (AuthZ) matrix tests across API endpoints."""

from __future__ import annotations

import os
import socket
import uuid
from urllib.parse import urlparse

import httpx
import pytest

from app.core.config import Settings, get_settings
from app.main import create_app
from tests.auth_helpers import auth_headers

pytestmark = pytest.mark.security


def _db_url() -> str:
    return os.getenv("DATABASE_URL") or get_settings().DATABASE_URL


def _db_reachable(url: str) -> bool:
    parsed = urlparse(url.replace("postgresql+asyncpg://", "postgresql://"))
    try:
        host, port = parsed.hostname or "localhost", parsed.port or 5432
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


MATRIX_CASES: list[tuple[str, str, dict[str, object] | None, dict[str, set[int]]]] = [
    (
        "GET",
        "/api/v1/auth/me",
        None,
        {"anonymous": {401}, "viewer": {200}, "analyst": {200}, "admin": {200}},
    ),
    (
        "GET",
        "/api/v1/audit",
        None,
        {"anonymous": {401}, "viewer": {403}, "analyst": {403}, "admin": {200}},
    ),
    (
        "POST",
        "/api/v1/security/access-rules",
        {
            "subject_type": "role",
            "subject_value": "viewer",
            "schema_name": "core",
            "table_name": "orders",
            "effect": "deny",
        },
        {"anonymous": {401}, "viewer": {403}, "analyst": {403}},
    ),
    (
        "POST",
        "/api/v1/data-sources",
        {
            "name": "unauth-ds",
            "dialect": "postgres",
            "host": "localhost",
            "port": 5432,
            "database": "db",
            "username": "ro",
            "password": "pw",
        },
        {"anonymous": {401}, "viewer": {403}, "analyst": {403}},
    ),
    (
        "DELETE",
        f"/api/v1/data-sources/{uuid.UUID('00000000-0000-0000-0000-000000000001')}",
        None,
        {"anonymous": {401}, "viewer": {403}, "analyst": {403}, "admin": {404}},
    ),
    (
        "POST",
        "/api/v1/metadata-providers",
        {"name": "p", "provider_type": "local_registry", "is_active": True},
        {"anonymous": {401}, "viewer": {403}, "analyst": {403}},
    ),
    (
        "POST",
        "/api/v1/mcp/servers",
        {
            "name": "m",
            "transport": "sse",
            "url": "http://localhost:9999",
            "auth_type": "none",
            "timeout_seconds": 5,
            "enabled": True,
        },
        {"anonymous": {401}, "viewer": {403}, "analyst": {403}},
    ),
    (
        "POST",
        "/api/v1/context/sync",
        {},
        {"anonymous": {401}, "viewer": {403}, "analyst": {403}},
    ),
    (
        "POST",
        f"/api/v1/governance/conflicts/{uuid.UUID('00000000-0000-0000-0000-000000000001')}/resolve",
        {"status": "resolved", "resolved_by": "test"},
        {"anonymous": {401}, "viewer": {403}, "analyst": {403}, "admin": {404}},
    ),
    (
        "GET",
        "/api/v1/context/entities",
        None,
        {"anonymous": {401}, "viewer": {200}, "analyst": {200}, "admin": {200}},
    ),
    (
        "GET",
        "/api/v1/governance/metrics",
        None,
        {"anonymous": {401}, "viewer": {200}, "analyst": {200}, "admin": {200}},
    ),
]


async def test_authz_role_endpoint_matrix() -> None:
    """Verify strict 401/403 enforcement across anonymous, viewer, analyst, and admin."""
    url = _db_url()
    if not _db_reachable(url):
        pytest.skip("PostgreSQL not reachable for AuthZ matrix test")

    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL=url)
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            for method, path, body, expectations in MATRIX_CASES:
                for role_key, allowed_statuses in expectations.items():
                    headers = (
                        {}
                        if role_key == "anonymous"
                        else auth_headers(app, username=f"matrix-{role_key}", role=role_key)  # type: ignore[arg-type]
                    )
                    resp = await client.request(method, path, json=body, headers=headers)
                    assert resp.status_code in allowed_statuses, (
                        f"{method} {path} as {role_key} returned {resp.status_code}, "
                        f"expected {allowed_statuses}: {resp.text}"
                    )
