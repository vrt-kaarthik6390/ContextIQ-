"""Liveness and database readiness endpoints."""

from typing import Literal

import structlog
from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.core.config import Settings
from app.db.session import check_db_health

logger = structlog.get_logger("contextiq.health")
router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Response schema for the application liveness probe."""

    status: Literal["ok"]
    service: str
    version: str
    environment: str


class DatabaseHealthResponse(BaseModel):
    """Response schema for the database connectivity check."""

    status: Literal["ok", "error"]
    database: Literal["connected", "unreachable"]
    latency_ms: float
    detail: str | None = None


@router.get("/health", response_model=HealthResponse, summary="Application liveness check")
async def health_check(request: Request) -> HealthResponse:
    """Return service liveness metadata."""
    settings: Settings = request.app.state.settings
    return HealthResponse(
        status="ok",
        service="contextiq-backend",
        version=settings.APP_VERSION,
        environment=settings.APP_ENV,
    )


@router.get(
    "/health/db",
    response_model=DatabaseHealthResponse,
    summary="PostgreSQL readiness check",
    responses={503: {"model": DatabaseHealthResponse}},
)
async def database_health_check(request: Request) -> DatabaseHealthResponse | JSONResponse:
    """Verify PostgreSQL connectivity with SELECT 1 and report latency in milliseconds."""
    settings: Settings = request.app.state.settings
    healthy, latency_ms, error_name = await check_db_health(
        engine=request.app.state.db_engine,
        timeout_seconds=settings.DB_HEALTH_TIMEOUT_SECONDS,
    )
    if not healthy:
        logger.warning("database_health_failed", error=error_name, latency_ms=latency_ms)
        payload = DatabaseHealthResponse(
            status="error",
            database="unreachable",
            latency_ms=latency_ms,
            detail="Database connection failed",
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload.model_dump(),
        )

    return DatabaseHealthResponse(
        status="ok",
        database="connected",
        latency_ms=latency_ms,
    )
