"""Factory mapping configured metadata providers to native or MCP+fallback adapters."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database.connection.manager import ConnectionManager
from app.database.connection.secrets import SecretsCipher
from app.database.discovery.scanner import ScanResult
from app.mcp.client_manager import McpClientManager
from app.mcp.models import McpServerRuntimeConfig
from app.metadata.base.adapter import MetadataAdapter, MetadataConnectionError
from app.metadata.providers.datahub.adapter import DataHubAdapter
from app.metadata.providers.datahub.client import DataHubClient
from app.metadata.providers.datahub.mcp_adapter import DataHubMcpAdapter
from app.metadata.providers.fallback import FallbackMetadataAdapter
from app.metadata.providers.models import MetadataProviderConfig
from app.metadata.providers.openmetadata.adapter import OpenMetadataAdapter
from app.metadata.providers.openmetadata.client import OpenMetadataClient
from app.metadata.providers.openmetadata.mcp_adapter import OpenMetadataMcpAdapter
from app.metadata.registry.local_registry import LocalRegistryAdapter

DEFAULT_OM_MCP_TOOLS = [
    "company_context",
    "search_metadata",
    "semantic_search",
    "get_entity_details",
    "get_persona_context",
    "get_user_context",
    "find_context",
    "get_concept_context",
    "describe_entity_type",
    "get_entity_lineage",
    "get_test_definitions",
    "root_cause_analysis",
    "ontology_describe",
]

DEFAULT_DH_MCP_TOOLS = [
    "search",
    "get_entities",
    "list_schema_fields",
    "get_lineage",
    "get_lineage_paths_between",
    "get_dataset_queries",
    "get_aspect_history",
    "get_me",
]


class UnsupportedMetadataProviderError(ValueError):
    """Raised when requesting an unknown metadata provider type."""


class MetadataProviderFactory:
    """Builds MetadataAdapter instances from DB config, optionally wrapped with MCP."""

    SUPPORTED_TYPES = ("openmetadata", "datahub", "local_registry")

    def __init__(
        self,
        cipher: SecretsCipher,
        session_factory: async_sessionmaker[AsyncSession],
        connection_manager: ConnectionManager,
        scan_cache: dict[UUID, ScanResult],
        mcp_client_manager: McpClientManager | None = None,
    ) -> None:
        self.cipher = cipher
        self.session_factory = session_factory
        self.connection_manager = connection_manager
        self.scan_cache = scan_cache
        self.mcp_client_manager = mcp_client_manager

    def build_local_registry(self) -> LocalRegistryAdapter:
        """Return the LocalRegistryAdapter for the no-catalog path."""
        return LocalRegistryAdapter(
            session_factory=self.session_factory,
            connection_manager=self.connection_manager,
            scan_cache=self.scan_cache,
        )

    def build_from_config(self, config: MetadataProviderConfig) -> MetadataAdapter:
        """Instantiate an adapter (and optional MCP+fallback wrapper) from DB config."""
        ptype = config.provider_type.strip().lower()
        if ptype == "local_registry":
            return self.build_local_registry()

        if not config.base_url:
            raise MetadataConnectionError(f"Provider '{config.name}' requires base_url")
        token = self.cipher.decrypt(config.encrypted_token) if config.encrypted_token else ""
        opts = dict(config.options or {})

        if ptype == "openmetadata":
            native = OpenMetadataAdapter(
                client=OpenMetadataClient(base_url=config.base_url, jwt_token=token)
            )
            mcp_url = opts.get("mcp_url")
            if mcp_url and self.mcp_client_manager is not None:
                mcp_cfg = McpServerRuntimeConfig(
                    id=f"om-mcp:{config.id}",
                    name=f"{config.name}-mcp",
                    transport="streamable_http",
                    url=str(mcp_url),
                    auth_type="bearer" if token else "none",
                    auth_token=token or None,
                    allowed_tools=list(opts.get("allowed_tools") or DEFAULT_OM_MCP_TOOLS),
                )
                return FallbackMetadataAdapter(
                    primary=OpenMetadataMcpAdapter(self.mcp_client_manager, mcp_cfg),
                    fallback=native,
                )
            return native

        if ptype == "datahub":
            native = DataHubAdapter(client=DataHubClient(base_url=config.base_url, token=token))
            mcp_url = opts.get("mcp_url")
            if mcp_url and self.mcp_client_manager is not None:
                mcp_cfg = McpServerRuntimeConfig(
                    id=f"dh-mcp:{config.id}",
                    name=f"{config.name}-mcp",
                    transport="streamable_http",
                    url=str(mcp_url),
                    auth_type="bearer" if token else "none",
                    auth_token=token or None,
                    allowed_tools=list(opts.get("allowed_tools") or DEFAULT_DH_MCP_TOOLS),
                )
                return FallbackMetadataAdapter(
                    primary=DataHubMcpAdapter(self.mcp_client_manager, mcp_cfg),
                    fallback=native,
                )
            return native

        raise UnsupportedMetadataProviderError(
            f"Unsupported metadata provider type '{config.provider_type}'"
        )

    async def resolve_adapter(
        self,
        session: AsyncSession,
        provider_name: str | None = None,
    ) -> MetadataAdapter:
        """Resolve an adapter by provider name/type, defaulting to active or local_registry."""
        if provider_name:
            requested = provider_name.strip().lower()
            if requested == "local_registry":
                return self.build_local_registry()

            row = await session.scalar(
                select(MetadataProviderConfig).where(
                    (MetadataProviderConfig.name == provider_name)
                    | (MetadataProviderConfig.provider_type == requested),
                    MetadataProviderConfig.is_active.is_(True),
                )
            )
            if row is not None:
                return self.build_from_config(row)
            raise UnsupportedMetadataProviderError(
                f"Metadata provider '{provider_name}' is not configured"
            )

        active = await session.scalar(
            select(MetadataProviderConfig)
            .where(MetadataProviderConfig.is_active.is_(True))
            .order_by(MetadataProviderConfig.created_at)
        )
        if active is not None:
            return self.build_from_config(active)
        return self.build_local_registry()
