"""Factory mapping configured metadata providers to MetadataAdapter instances."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database.connection.manager import ConnectionManager
from app.database.connection.secrets import SecretsCipher
from app.database.discovery.scanner import ScanResult
from app.metadata.base.adapter import MetadataAdapter, MetadataConnectionError
from app.metadata.providers.datahub.adapter import DataHubAdapter
from app.metadata.providers.datahub.client import DataHubClient
from app.metadata.providers.models import MetadataProviderConfig
from app.metadata.providers.openmetadata.adapter import OpenMetadataAdapter
from app.metadata.providers.openmetadata.client import OpenMetadataClient
from app.metadata.registry.local_registry import LocalRegistryAdapter


class UnsupportedMetadataProviderError(ValueError):
    """Raised when requesting an unknown metadata provider type."""


class MetadataProviderFactory:
    """Builds MetadataAdapter instances from DB config or local_registry fallback."""

    SUPPORTED_TYPES = ("openmetadata", "datahub", "local_registry")

    def __init__(
        self,
        cipher: SecretsCipher,
        session_factory: async_sessionmaker[AsyncSession],
        connection_manager: ConnectionManager,
        scan_cache: dict[UUID, ScanResult],
    ) -> None:
        self.cipher = cipher
        self.session_factory = session_factory
        self.connection_manager = connection_manager
        self.scan_cache = scan_cache

    def build_local_registry(self) -> LocalRegistryAdapter:
        """Return the LocalRegistryAdapter for the no-catalog path."""
        return LocalRegistryAdapter(
            session_factory=self.session_factory,
            connection_manager=self.connection_manager,
            scan_cache=self.scan_cache,
        )

    def build_from_config(self, config: MetadataProviderConfig) -> MetadataAdapter:
        """Instantiate an adapter from a persisted MetadataProviderConfig row."""
        ptype = config.provider_type.strip().lower()
        if ptype == "local_registry":
            return self.build_local_registry()

        if not config.base_url:
            raise MetadataConnectionError(f"Provider '{config.name}' requires base_url")
        token = self.cipher.decrypt(config.encrypted_token) if config.encrypted_token else ""

        if ptype == "openmetadata":
            client = OpenMetadataClient(base_url=config.base_url, jwt_token=token)
            return OpenMetadataAdapter(client=client)

        if ptype == "datahub":
            client = DataHubClient(base_url=config.base_url, token=token)
            return DataHubAdapter(client=client)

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
