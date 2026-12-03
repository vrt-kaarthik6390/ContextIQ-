"""Shared runtime container injected into ContextIQ LangGraph node callables."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.database.connection.manager import ConnectionManager
from app.llm.base import EmbeddingClient, LLMClient
from app.metadata.providers.factory import MetadataProviderFactory
from app.rag.retrieval.hybrid import HybridRetriever
from app.rag.vectorstore import VectorStore


@dataclass
class AgentRuntime:
    """Dependencies available to LangGraph workflow nodes."""

    session_factory: async_sessionmaker[AsyncSession]
    llm_client: LLMClient
    embedding_client: EmbeddingClient
    vector_store: VectorStore
    hybrid_retriever: HybridRetriever
    connection_manager: ConnectionManager
    metadata_factory: MetadataProviderFactory
    scan_cache: dict[UUID, Any]
    settings: Settings
    node_timeout_seconds: float = 15.0
    db_adapter_calls: int = 0
    metadata_provider_calls: int = 0
    live_telemetry: list[dict[str, Any]] = field(default_factory=list)
