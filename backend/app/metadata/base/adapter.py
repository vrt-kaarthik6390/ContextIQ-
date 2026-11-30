"""Abstract MetadataAdapter interface and typed provider exceptions."""

from __future__ import annotations

from abc import ABC, abstractmethod
from types import TracebackType
from typing import Self

from app.metadata.base.capabilities import ProviderCapabilities
from app.metadata.base.models import (
    GlossaryTerm,
    LineageGraph,
    MetadataAsset,
    MetadataConnectionTestResult,
    Owner,
    QualityStatus,
    SchemaField,
)


class MetadataAdapterError(Exception):
    """Base error raised by metadata catalog adapters."""


class MetadataConnectionError(MetadataAdapterError):
    """Raised when connecting to or authenticating against a metadata provider fails."""


class AssetNotFoundError(MetadataAdapterError):
    """Raised when a requested asset or identifier cannot be found."""


class UnsupportedOperation(MetadataAdapterError):
    """Raised when calling an operation not declared in ProviderCapabilities."""


class MetadataAdapter(ABC):
    """Abstract interface implemented by OpenMetadata, DataHub, and LocalRegistry."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Canonical provider identifier (e.g. 'openmetadata', 'datahub', 'local_registry')."""

    @property
    @abstractmethod
    def capabilities(self) -> ProviderCapabilities:
        """Return declared capability flags for this provider."""

    @abstractmethod
    async def test_connection(self) -> MetadataConnectionTestResult:
        """Verify live connectivity and credentials."""

    @abstractmethod
    async def search_assets(
        self,
        query: str,
        asset_type: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> list[MetadataAsset]:
        """Search assets in the catalog matching a text query."""

    @abstractmethod
    async def get_asset(self, asset_id: str) -> MetadataAsset:
        """Retrieve a single asset by provider ID or qualified name."""

    @abstractmethod
    async def get_schema(self, asset_id: str) -> list[SchemaField]:
        """Retrieve normalized column/field schema metadata for an asset."""

    @abstractmethod
    async def get_owners(self, asset_id: str) -> list[Owner]:
        """Retrieve owner teams/users for an asset."""

    @abstractmethod
    async def get_glossary_terms(self, query: str | None = None) -> list[GlossaryTerm]:
        """List or search business glossary terms."""

    @abstractmethod
    async def get_lineage(self, asset_id: str, depth: int = 2) -> LineageGraph:
        """Retrieve upstream and downstream lineage up to `depth` hops."""

    @abstractmethod
    async def get_quality_status(self, asset_id: str) -> QualityStatus:
        """Retrieve latest data quality / test suite status for an asset."""

    async def close(self) -> None:
        """Release underlying HTTP clients or database resources."""
        return None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()
