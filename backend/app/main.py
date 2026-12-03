"""FastAPI application factory and entrypoint."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import context, data_sources, governance, health, mcp, metadata
from app.context_graph.ingestion.sync import GraphSyncService
from app.context_graph.service import ContextGraphService
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.middleware import RequestIDMiddleware
from app.database.connection.manager import ConnectionManager
from app.database.connection.registry import create_default_registry
from app.database.connection.secrets import SecretsCipher
from app.db.session import dispose_db, init_db
from app.governance.service import GovernanceService
from app.mcp.client_manager import McpClientManager
from app.metadata.providers.factory import MetadataProviderFactory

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

        encryption_key = app_settings.SECRETS_ENCRYPTION_KEY
        if not encryption_key and app_settings.APP_ENV == "test":
            encryption_key = SecretsCipher.generate_key()

        registry = create_default_registry()
        cipher = SecretsCipher(encryption_key)
        connection_manager = ConnectionManager(registry=registry, cipher=cipher)
        mcp_client_manager = McpClientManager()
        scan_cache: dict = {}

        metadata_factory = MetadataProviderFactory(
            cipher=cipher,
            session_factory=app.state.db_session_factory,
            connection_manager=connection_manager,
            scan_cache=scan_cache,
            mcp_client_manager=mcp_client_manager,
        )
        sync_service = GraphSyncService(
            session_factory=app.state.db_session_factory,
            connection_manager=connection_manager,
            metadata_factory=metadata_factory,
            scan_cache=scan_cache,
        )
        context_graph_service = ContextGraphService(sync_service=sync_service)
        governance_service = GovernanceService(metadata_factory=metadata_factory)

        app.state.secrets_cipher = cipher
        app.state.connection_manager = connection_manager
        app.state.mcp_client_manager = mcp_client_manager
        app.state.scan_cache = scan_cache
        app.state.metadata_provider_factory = metadata_factory
        app.state.context_graph_sync_service = sync_service
        app.state.context_graph_service = context_graph_service
        app.state.governance_service = governance_service

        logger.info(
            "backend_started",
            app_name=app_settings.APP_NAME,
            version=app_settings.APP_VERSION,
            environment=app_settings.APP_ENV,
            dialects=registry.supported_dialects(),
        )
        try:
            yield
        finally:
            await mcp_client_manager.close_all()
            await connection_manager.close_all()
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
    application.include_router(data_sources.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(metadata.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(mcp.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(context.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(governance.router, prefix=app_settings.API_V1_PREFIX)

    return application


app = create_app()
