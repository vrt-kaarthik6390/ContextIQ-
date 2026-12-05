"""Tests for /api/v1/data-sources endpoints (unit lifecycle + live demo integration)."""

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


def _is_tcp_reachable(database_url: str, timeout: float = 1.0) -> bool:
    parsed = urlparse(database_url.replace("postgresql+asyncpg://", "postgresql://"))
    host = parsed.hostname or "localhost"
    port = parsed.port or 5432
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _resolve_app_db_url() -> str:
    return os.getenv("DATABASE_URL") or get_settings().DATABASE_URL


@asynccontextmanager
async def _api_client() -> AsyncIterator[httpx.AsyncClient]:
    db_url = _resolve_app_db_url()
    if not _is_tcp_reachable(db_url):
        pytest.skip("ContextIQ app PostgreSQL is not reachable")

    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL=db_url,
    )
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=auth_headers(app)
        ) as client:
            yield client


async def test_data_source_crud_and_secret_redaction() -> None:
    """Register, list, fetch, fail-test (502), and delete a data source without leaking secrets."""
    unique_name = f"test-src-{uuid.uuid4().hex[:8]}"
    secret_pw = "ultra-secret-password-987"
    async with _api_client() as client:
        bad_dialect = await client.post(
            "/api/v1/data-sources",
            json={
                "name": f"{unique_name}-bad",
                "dialect": "oracle",
                "host": "127.0.0.1",
                "port": 1521,
                "database": "orcl",
                "username": "ro",
                "password": secret_pw,
            },
        )
        assert bad_dialect.status_code == 422

        create_res = await client.post(
            "/api/v1/data-sources",
            json={
                "name": unique_name,
                "dialect": "postgres",
                "host": "127.0.0.1",
                "port": 59999,
                "database": "nonexistent",
                "username": "contextiq_ro",
                "password": secret_pw,
                "options": {"ssl": False},
            },
        )
        assert create_res.status_code == 201
        created_text = create_res.text
        assert secret_pw not in created_text
        assert "encrypted_password" not in created_text
        ds_id = create_res.json()["id"]

        try:
            list_res = await client.get("/api/v1/data-sources")
            assert list_res.status_code == 200
            assert secret_pw not in list_res.text
            assert any(item["id"] == ds_id for item in list_res.json())

            get_res = await client.get(f"/api/v1/data-sources/{ds_id}")
            assert get_res.status_code == 200
            assert get_res.json()["name"] == unique_name
            assert "password" not in get_res.json()

            test_res = await client.post(f"/api/v1/data-sources/{ds_id}/test")
            assert test_res.status_code == 502
            assert secret_pw not in test_res.text
        finally:
            del_res = await client.delete(f"/api/v1/data-sources/{ds_id}")
            assert del_res.status_code == 204

        missing_res = await client.get(f"/api/v1/data-sources/{ds_id}")
        assert missing_res.status_code == 404


@pytest.mark.integration
@pytest.mark.parametrize("dialect", ["postgres", "mysql"])
async def test_data_source_api_scan_and_tables_live(dialect: str) -> None:
    """Register, test, scan, and inspect tables via API against live demo DBs."""
    ro_user = os.getenv("DEMO_RO_USER", "contextiq_ro")
    ro_password = os.environ["DEMO_RO_PASSWORD"]
    host = (
        os.getenv("DEMO_PG_HOST", "localhost")
        if dialect == "postgres"
        else os.getenv("DEMO_MYSQL_HOST", "localhost")
    )
    port = (
        int(os.getenv("DEMO_PG_PORT", "5434"))
        if dialect == "postgres"
        else int(os.getenv("DEMO_MYSQL_PORT", "3307"))
    )
    database = (
        os.getenv("DEMO_PG_DB", "demo_ecommerce")
        if dialect == "postgres"
        else os.getenv("DEMO_MYSQL_DATABASE", "core")
    )

    unique_name = f"api-int-{dialect}-{uuid.uuid4().hex[:8]}"
    async with _api_client() as client:
        create_res = await client.post(
            "/api/v1/data-sources",
            json={
                "name": unique_name,
                "dialect": dialect,
                "host": host,
                "port": port,
                "database": database,
                "username": ro_user,
                "password": ro_password,
            },
        )
        assert create_res.status_code == 201
        ds_id = create_res.json()["id"]

        try:
            test_res = await client.post(f"/api/v1/data-sources/{ds_id}/test")
            assert test_res.status_code == 200
            assert test_res.json()["ok"] is True

            scan_res = await client.post(f"/api/v1/data-sources/{ds_id}/scan")
            assert scan_res.status_code == 200
            scan_data = scan_res.json()
            assert scan_data["dialect"] == dialect
            assert len(scan_data["tables"]) == 14
            assert len(scan_data["views"]) == 3
            assert ro_password not in scan_res.text

            tables_res = await client.get(f"/api/v1/data-sources/{ds_id}/tables?schema=core")
            assert tables_res.status_code == 200
            assert len(tables_res.json()) == 6

            customers_res = await client.get(f"/api/v1/data-sources/{ds_id}/tables/core/customers")
            assert customers_res.status_code == 200
            assert customers_res.json()["primary_keys"] == ["customer_id"]
        finally:
            await client.delete(f"/api/v1/data-sources/{ds_id}")
