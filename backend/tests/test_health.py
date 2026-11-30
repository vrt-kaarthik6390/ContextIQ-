"""Tests for health endpoints, database health checks, and X-Request-ID middleware."""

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


def _get_unused_local_port() -> int:
    """Reserve and release an unused ephemeral localhost TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _resolve_test_database_url() -> str:
    """Resolve DATABASE_URL for host or container test execution."""
    env_url = os.getenv("DATABASE_URL")
    if env_url:
        return env_url
    return get_settings().DATABASE_URL


def _is_tcp_reachable(database_url: str, timeout: float = 1.0) -> bool:
    """Return True if the host/port in database_url accepts a TCP connection."""
    parsed = urlparse(database_url.replace("postgresql+asyncpg://", "postgresql://"))
    host = parsed.hostname or "localhost"
    port = parsed.port or 5432
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


@asynccontextmanager
async def _client_for_settings(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    """Create an AsyncClient wired to a FastAPI app with full lifespan execution."""
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client


async def test_health_endpoint_root_and_v1() -> None:
    """GET /health and /api/v1/health return 200 with service metadata and X-Request-ID."""
    settings = Settings(_env_file=None, APP_ENV="test")
    async with _client_for_settings(settings) as client:
        for path in ("/health", "/api/v1/health"):
            response = await client.get(path)
            assert response.status_code == 200
            body = response.json()
            assert body["status"] == "ok"
            assert body["service"] == "contextiq-backend"
            assert body["environment"] == "test"
            request_id = response.headers.get("x-request-id")
            assert request_id is not None
            uuid.UUID(request_id)


async def test_request_id_header_is_preserved_when_provided() -> None:
    """Incoming X-Request-ID header is echoed back in the response."""
    settings = Settings(_env_file=None, APP_ENV="test")
    async with _client_for_settings(settings) as client:
        response = await client.get("/health", headers={"X-Request-ID": "req-phase0-trace-123"})
        assert response.status_code == 200
        assert response.headers.get("x-request-id") == "req-phase0-trace-123"


async def test_health_db_returns_503_when_db_unreachable() -> None:
    """GET /health/db returns 503 when PostgreSQL is unreachable."""
    dead_port = _get_unused_local_port()
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL=f"postgresql+asyncpg://contextiq:invalid@127.0.0.1:{dead_port}/contextiq",
        DB_HEALTH_TIMEOUT_SECONDS=0.5,
    )
    async with _client_for_settings(settings) as client:
        response = await client.get("/health/db")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "error"
        assert body["database"] == "unreachable"
        assert isinstance(body["latency_ms"], float)


@pytest.mark.db
async def test_health_db_connected_against_postgres() -> None:
    """GET /health/db succeeds with 200 and latency_ms when PostgreSQL is running."""
    database_url = _resolve_test_database_url()
    if not _is_tcp_reachable(database_url):
        pytest.skip(
            "PostgreSQL is not reachable at DATABASE_URL; start compose db to run live DB tests."
        )

    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL=database_url)
    async with _client_for_settings(settings) as client:
        for path in ("/health/db", "/api/v1/health/db"):
            response = await client.get(path)
            assert response.status_code == 200
            body = response.json()
            assert body["status"] == "ok"
            assert body["database"] == "connected"
            assert isinstance(body["latency_ms"], float)
            assert body["latency_ms"] >= 0.0
