"""FastAPI application factory and entrypoint."""

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.agents.runtime import AgentRuntime
from app.agents.service import ChatAgentService
from app.api import (
    audit,
    auth,
    chat,
    context,
    data_sources,
    documents,
    governance,
    health,
    mcp,
    metadata,
    responses,
    retrieve,
)
from app.context_graph.ingestion.sync import GraphSyncService
from app.context_graph.service import ContextGraphService
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.middleware import (
    PerUserRateLimiter,
    RequestIDMiddleware,
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
)
from app.database.connection.manager import ConnectionManager
from app.database.connection.registry import create_default_registry
from app.database.connection.secrets import SecretsCipher
from app.db.session import dispose_db, init_db
from app.governance.service import GovernanceService
from app.llm.factory import create_embedding_client, create_llm_client
from app.mcp.client_manager import McpClientManager
from app.metadata.providers.factory import MetadataProviderFactory
from app.observability.metrics import router as metrics_router
from app.rag.baseline import VectorOnlyBaselineRetriever
from app.rag.ingestion.pipeline import DocumentIngestionService
from app.rag.retrieval.hybrid import HybridRetriever
from app.rag.vectorstore import ChromaVectorStore
from app.security.auth import build_auth_provider, seed_dev_users_and_access

logger = structlog.get_logger("contextiq.app")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct and configure the FastAPI application instance."""
    app_settings = settings or get_settings()
    if not app_settings.AUTH_JWT_SECRET and app_settings.APP_ENV in ("test", "development"):
        app_settings = app_settings.model_copy(
            update={"AUTH_JWT_SECRET": secrets.token_urlsafe(32)}
        )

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

        use_fake_llm = app_settings.APP_ENV == "test" or app_settings.E2E_FAKE_LLM
        use_fake_embeddings = app_settings.APP_ENV == "test"
        llm_client = create_llm_client(app_settings, force_fake=use_fake_llm)
        embedding_client = create_embedding_client(app_settings, force_fake=use_fake_embeddings)
        if not use_fake_embeddings and app_settings.EMBEDDING_PROVIDER == "local":
            try:
                await embedding_client.embed_texts(["warmup"])
            except Exception as exc:
                logger.warning("embedding_warmup_failed", reason=str(exc))
        vector_store = ChromaVectorStore(
            host=app_settings.CHROMA_HOST,
            port=app_settings.CHROMA_PORT,
            collection_name=app_settings.CHROMA_COLLECTION,
        )
        document_ingestion_service = DocumentIngestionService(
            embedding_client=embedding_client,
            vector_store=vector_store,
            batch_size=app_settings.EMBEDDING_BATCH_SIZE,
        )
        hybrid_retriever = HybridRetriever(
            embedding_client=embedding_client,
            vector_store=vector_store,
            graph_weight=app_settings.RAG_GRAPH_WEIGHT,
            vector_weight=app_settings.RAG_VECTOR_WEIGHT,
            rrf_k=app_settings.RAG_RRF_K,
        )
        baseline_retriever = VectorOnlyBaselineRetriever(
            embedding_client=embedding_client,
            vector_store=vector_store,
        )

        # Initialize Postgres checkpointer for LangGraph with clean fallback if unavailable
        pg_pool: AsyncConnectionPool[Any] | None = None
        checkpointer: Any = MemorySaver()
        try:
            pg_dsn = app_settings.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")
            pg_pool = AsyncConnectionPool(
                conninfo=pg_dsn,
                min_size=1,
                max_size=5,
                open=False,
                kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
            )
            await pg_pool.open(wait=True, timeout=3.0)
            saver = AsyncPostgresSaver(pg_pool)
            await saver.setup()
            checkpointer = saver
        except Exception as exc:
            logger.warning("langgraph_postgres_checkpointer_fallback", reason=str(exc))
            if pg_pool is not None:
                await pg_pool.close()
                pg_pool = None

        agent_runtime = AgentRuntime(
            session_factory=app.state.db_session_factory,
            llm_client=llm_client,
            embedding_client=embedding_client,
            vector_store=vector_store,
            hybrid_retriever=hybrid_retriever,
            connection_manager=connection_manager,
            metadata_factory=metadata_factory,
            scan_cache=scan_cache,
            settings=app_settings,
        )
        chat_agent_service = ChatAgentService(
            runtime=agent_runtime,
            checkpointer=checkpointer,
        )

        app.state.secrets_cipher = cipher
        app.state.connection_manager = connection_manager
        app.state.mcp_client_manager = mcp_client_manager
        app.state.scan_cache = scan_cache
        app.state.metadata_provider_factory = metadata_factory
        app.state.context_graph_sync_service = sync_service
        app.state.context_graph_service = context_graph_service
        app.state.governance_service = governance_service
        app.state.llm_client = llm_client
        app.state.embedding_client = embedding_client
        app.state.vector_store = vector_store
        app.state.document_ingestion_service = document_ingestion_service
        app.state.hybrid_retriever = hybrid_retriever
        app.state.baseline_retriever = baseline_retriever
        app.state.agent_runtime = agent_runtime
        app.state.chat_agent_service = chat_agent_service
        app.state.langgraph_checkpointer = checkpointer

        auth_provider = build_auth_provider(
            app_settings, jwt_secret=app_settings.AUTH_JWT_SECRET
        )
        app.state.auth_provider = auth_provider
        app.state.chat_rate_limiter = PerUserRateLimiter(
            requests_per_minute=app_settings.RATE_LIMIT_CHAT_RPM
        )
        app.state.sql_rate_limiter = PerUserRateLimiter(
            requests_per_minute=app_settings.RATE_LIMIT_SQL_RPM
        )
        try:
            async with app.state.db_session_factory() as seed_sess:
                await seed_dev_users_and_access(seed_sess, app_settings)
        except Exception as exc:
            logger.warning("security_seed_skipped", reason=str(exc))

        logger.info(
            "backend_started",
            app_name=app_settings.APP_NAME,
            version=app_settings.APP_VERSION,
            environment=app_settings.APP_ENV,
            dialects=registry.supported_dialects(),
            llm_provider=llm_client.provider_name,
            embedding_provider=embedding_client.provider_name,
            checkpointer=type(checkpointer).__name__,
        )
        try:
            yield
        finally:
            if pg_pool is not None:
                await pg_pool.close()
            await llm_client.close()
            await embedding_client.close()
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
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID", "X-Break-Glass-PII"],
    )
    application.add_middleware(SecurityHeadersMiddleware)
    application.add_middleware(
        RequestSizeLimitMiddleware,
        max_bytes=app_settings.MAX_REQUEST_BODY_BYTES,
        path_overrides={f"{app_settings.API_V1_PREFIX}/documents": 15 * 1024 * 1024},
    )
    application.add_middleware(RequestIDMiddleware)

    @application.exception_handler(Exception)
    async def sanitized_unhandled_exception(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("unhandled_server_error", error_type=type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error."},
        )

    application.include_router(metrics_router)
    application.include_router(health.router)
    application.include_router(health.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(auth.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(audit.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(responses.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(data_sources.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(metadata.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(mcp.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(context.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(governance.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(documents.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(retrieve.router, prefix=app_settings.API_V1_PREFIX)
    application.include_router(chat.router, prefix=app_settings.API_V1_PREFIX)

    return application


app = create_app()
