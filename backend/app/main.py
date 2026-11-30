"""FastAPI application factory and entrypoint."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import health
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.middleware import RequestIDMiddleware
from app.db.session import dispose_db, init_db

logger = structlog.get_logger("contextiq.app")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct and configure the FastAPI application instance."""
    app_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(
            log_level=app_settings.LOG_LEVEL,
            json_logs=app_settings.is_production,
        )
        init_db(app, app_settings)
        logger.info(
            "backend_started",
            app_name=app_settings.APP_NAME,
            version=app_settings.APP_VERSION,
            environment=app_settings.APP_ENV,
        )
        try:
            yield
        finally:
            await dispose_db(app)
            logger.info("backend_stopped")

    docs_enabled = not app_settings.is_production
    application = FastAPI(
        title=app_settings.APP_NAME,
        version=app_settings.APP_VERSION,
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )
    application.state.settings = app_settings

    application.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.add_middleware(RequestIDMiddleware)

    application.include_router(health.router)
    application.include_router(health.router, prefix=app_settings.API_V1_PREFIX)

    return application


app = create_app()
