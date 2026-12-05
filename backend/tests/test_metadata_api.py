"""Tests for /api/v1/metadata-providers and /api/v1/metadata/* endpoints."""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlparse

import httpx
import pytest

from app.core.config import Settings, get_settings
from app.main import create_app
from tests.auth_helpers import auth_headers


def _is_tcp_reachable(url_or_dsn: str, timeout: float = 1.0) -> bool:
    cleaned = url_or_dsn.replace("postgresql+asyncpg://", "postgresql://")
    parsed = urlparse(cleaned)
    host = parsed.hostname or "localhost"
    port = parsed.port or 5432
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


@asynccontextmanager
async def _api_client() -> AsyncIterator[httpx.AsyncClient]:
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
            yield client


async def test_metadata_provider_crud_and_501_for_missing_capability() -> None:
    """Provider CRUD redacts tokens, 502 on bad URL, and 501 for unsupported lineage."""
    secret_tok = "om-secret-token-xyz"
    name = f"test-om-{uuid.uuid4().hex[:8]}"
    async with _api_client() as client:
        create_res = await client.post(
            "/api/v1/metadata-providers",
            json={
                "name": name,
                "provider_type": "openmetadata",
                "base_url": "http://127.0.0.1:59998/api",
                "token": secret_tok,
                "is_active": False,
            },
        )
        assert create_res.status_code == 201
        assert secret_tok not in create_res.text
        assert "encrypted_token" not in create_res.text
        provider_id = create_res.json()["id"]

        try:
            list_res = await client.get("/api/v1/metadata-providers")
            assert list_res.status_code == 200
            assert secret_tok not in list_res.text

            test_res = await client.post(f"/api/v1/metadata-providers/{provider_id}/test")
            assert test_res.status_code == 502
            assert secret_tok not in test_res.text

            # Explicitly targeting local_registry for unsupported lineage returns 501
            lineage_res = await client.get(
                "/api/v1/metadata/lineage/core.customers",
                params={"provider": "local_registry"},
            )
            assert lineage_res.status_code == 501
            assert "does not support" in lineage_res.json()["detail"]
        finally:
            del_res = await client.delete(f"/api/v1/metadata-providers/{provider_id}")
            assert del_res.status_code == 204


@pytest.mark.integration
@pytest.mark.requires_openmetadata
async def test_metadata_api_with_live_openmetadata() -> None:
    """Register OpenMetadata provider, test connection, search, get asset & lineage via API."""
    om_url = os.getenv("OPENMETADATA_URL", "http://localhost:8585/api")
    om_token = os.getenv("OPENMETADATA_JWT_TOKEN", "")
    if not om_token or not _is_tcp_reachable(om_url):
        pytest.skip("OpenMetadata is not running or OPENMETADATA_JWT_TOKEN is unset")

    name = f"live-om-{uuid.uuid4().hex[:8]}"
    async with _api_client() as client:
        create_res = await client.post(
            "/api/v1/metadata-providers",
            json={
                "name": name,
                "provider_type": "openmetadata",
                "base_url": om_url,
                "token": om_token,
                "is_active": True,
            },
        )
        assert create_res.status_code == 201
        provider_id = create_res.json()["id"]

        try:
            test_res = await client.post(f"/api/v1/metadata-providers/{provider_id}/test")
            assert test_res.status_code == 200
            assert test_res.json()["ok"] is True

            search_res = await client.get(
                "/api/v1/metadata/search",
                params={"provider": "openmetadata", "q": "monthly_active_users"},
            )
            assert search_res.status_code == 200
            assets = search_res.json()
            mau = next(a for a in assets if a["qualified_name"] == "analytics.monthly_active_users")

            asset_res = await client.get(
                f"/api/v1/metadata/assets/{mau['id']}",
                params={"provider": "openmetadata"},
            )
            assert asset_res.status_code == 200
            assert any(o["name"] == "Analytics Team" for o in asset_res.json()["owners"])

            lineage_res = await client.get(
                f"/api/v1/metadata/lineage/{mau['id']}",
                params={"provider": "openmetadata", "depth": 2},
            )
            assert lineage_res.status_code == 200
            assert len(lineage_res.json()["edges"]) >= 1
        finally:
            await client.delete(f"/api/v1/metadata-providers/{provider_id}")
