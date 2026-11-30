"""DataHub implementation of MetadataAdapter.

Status: implemented, fixture-tested, NOT live-tested.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

from app.metadata.base.adapter import (
    AssetNotFoundError,
    MetadataAdapter,
    MetadataConnectionError,
    UnsupportedOperation,
)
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
from app.metadata.normalization.asset_normalizer import (
    normalize_datahub_asset,
    normalize_datahub_glossary_term,
    normalize_qualified_name,
)
from app.metadata.normalization.lineage_normalizer import normalize_datahub_lineage
from app.metadata.providers.datahub.client import DataHubClient


class DataHubAdapter(MetadataAdapter):
    """DataHub MetadataAdapter backed by GraphQL APIs (fixture-tested, NOT live-tested)."""

    _CAPABILITIES = ProviderCapabilities(
        search=True,
        assets=True,
        schema=True,
        owners=True,
        glossary=True,
        lineage=True,
        column_lineage=False,
        quality=False,
        mcp_available=False,
    )

    def __init__(self, client: DataHubClient) -> None:
        self.client = client

    @property
    def provider_name(self) -> str:
        """Return canonical DataHub provider identifier."""
        return "datahub"

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Declare supported DataHub capabilities."""
        return self._CAPABILITIES

    async def test_connection(self) -> MetadataConnectionTestResult:
        """Ping DataHub GraphQL `appConfig` endpoint."""
        start = time.perf_counter()
        try:
            data = await self.client.get_app_config()
        except MetadataConnectionError as exc:
            raise MetadataConnectionError(str(exc)) from exc
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        version = (data.get("appConfig") or {}).get("appVersion")
        return MetadataConnectionTestResult(
            ok=True,
            provider=self.provider_name,
            latency_ms=latency_ms,
            version=str(version) if version else None,
        )

    async def search_assets(
        self,
        query: str,
        asset_type: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> list[MetadataAsset]:
        """Search DataHub datasets and normalize to MetadataAsset."""
        data = await self.client.search_datasets(query=query, start=offset, count=limit)
        now = datetime.now(UTC)
        results: list[MetadataAsset] = []
        for item in (data.get("search") or {}).get("searchResults") or []:
            entity = item.get("entity") or {}
            if not entity:
                continue
            asset = normalize_datahub_asset(entity, retrieved_at=now)
            if asset_type and asset.type != asset_type:
                continue
            results.append(asset)
        return results

    async def get_asset(self, asset_id: str) -> MetadataAsset:
        """Retrieve a DataHub dataset by URN or canonical `<schema>.<table>` name."""
        cleaned = asset_id.removeprefix("datahub:")
        if cleaned.startswith("urn:li:dataset:"):
            data = await self.client.get_dataset(cleaned)
            dataset = data.get("dataset")
            if not dataset:
                raise AssetNotFoundError(f"DataHub dataset '{cleaned}' not found")
            return normalize_datahub_asset(dataset, retrieved_at=datetime.now(UTC))

        target_norm = normalize_qualified_name(cleaned)
        matches = await self.search_assets(cleaned, limit=15)
        for match in matches:
            if match.qualified_name == target_norm:
                return match
        raise AssetNotFoundError(f"DataHub dataset '{asset_id}' not found")

    async def get_schema(self, asset_id: str) -> list[SchemaField]:
        """Return normalized schema fields for a DataHub dataset."""
        return (await self.get_asset(asset_id)).schema_fields

    async def get_owners(self, asset_id: str) -> list[Owner]:
        """Return owners for a DataHub dataset."""
        return (await self.get_asset(asset_id)).owners

    async def get_glossary_terms(self, query: str | None = None) -> list[GlossaryTerm]:
        """Retrieve DataHub glossary terms."""
        data = await self.client.search_glossary_terms(query=query or "*")
        now = datetime.now(UTC)
        terms: list[GlossaryTerm] = []
        for item in (data.get("search") or {}).get("searchResults") or []:
            entity = item.get("entity") or {}
            if entity:
                terms.append(normalize_datahub_glossary_term(entity, retrieved_at=now))
        return terms

    async def get_lineage(self, asset_id: str, depth: int = 2) -> LineageGraph:
        """Query upstream and downstream lineage in DataHub."""
        root = await self.get_asset(asset_id)
        urn = root.provider_asset_id
        upstream = await self.client.search_lineage(urn=urn, direction="UPSTREAM")
        downstream = await self.client.search_lineage(urn=urn, direction="DOWNSTREAM")
        return normalize_datahub_lineage(
            root_asset=root,
            upstream_payload=upstream,
            downstream_payload=downstream,
            retrieved_at=datetime.now(UTC),
        )

    async def get_quality_status(self, asset_id: str) -> QualityStatus:
        """Raise UnsupportedOperation since DataHub quality assertions are not supported."""
        raise UnsupportedOperation(
            "Provider 'datahub' does not support 'get_quality_status' in this version"
        )

    async def close(self) -> None:
        """Close the underlying DataHub HTTP client."""
        await self.client.close()
