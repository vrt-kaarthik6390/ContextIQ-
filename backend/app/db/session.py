"""Async SQLAlchemy engine, session factory, and health check utilities."""

import asyncio
import time
from collections.abc import AsyncGenerator

from fastapi import FastAPI, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


def create_engine(database_url: str, pool_size: int = 5, max_overflow: int = 10) -> AsyncEngine:
    """Create an async SQLAlchemy engine."""
    return create_async_engine(
        database_url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_pre_ping=True,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create an async session factory bound to the given engine."""
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


def init_db(app: FastAPI, settings: Settings) -> None:
    """Initialize and attach the async DB engine and session factory to app.state."""
    engine = create_engine(
        database_url=settings.DATABASE_URL,
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
    )
    app.state.db_engine = engine
    app.state.db_session_factory = create_session_factory(engine)


async def dispose_db(app: FastAPI) -> None:
    """Dispose the async DB engine attached to app.state."""
    engine: AsyncEngine | None = getattr(app.state, "db_engine", None)
    if engine is not None:
        await engine.dispose()


async def get_db_session(request: Request) -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an async database session."""
    session_factory: async_sessionmaker[AsyncSession] = request.app.state.db_session_factory
    async with session_factory() as session:
        yield session


async def check_db_health(
    engine: AsyncEngine,
    timeout_seconds: float = 2.0,
) -> tuple[bool, float, str | None]:
    """Execute SELECT 1 against PostgreSQL and return (healthy, latency_ms, error)."""
    start = time.perf_counter()

    async def _probe() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    try:
        await asyncio.wait_for(_probe(), timeout=timeout_seconds)
    except Exception as exc:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return False, latency_ms, type(exc).__name__

    latency_ms = round((time.perf_counter() - start) * 1000, 2)
    return True, latency_ms, None
