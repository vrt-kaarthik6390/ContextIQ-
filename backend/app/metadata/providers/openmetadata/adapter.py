"""OpenMetadata implementation of MetadataAdapter."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from typing import Any

from app.metadata.base.adapter import AssetNotFoundError, MetadataAdapter, MetadataConnectionError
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
    normalize_openmetadata_asset,
    normalize_openmetadata_glossary_term,
    normalize_openmetadata_quality,
    normalize_qualified_name,
)
from app.metadata.normalization.lineage_normalizer import normalize_openmetadata_lineage
from app.metadata.providers.openmetadata.client import OpenMetadataClient


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except ValueError:
        return False


class OpenMetadataAdapter(MetadataAdapter):
    """Live-tested MetadataAdapter backed by OpenMetadata REST APIs."""

    _CAPABILITIES = ProviderCapabilities(
        search=True,
        assets=True,
        schema=True,
        owners=True,
        glossary=True,
        lineage=True,
        column_lineage=True,
        quality=True,
        mcp_available=False,
    )

    def __init__(self, client: OpenMetadataClient) -> None:
        self.client = client

    @property
    def provider_name(self) -> str:
        """Return canonical OpenMetadata provider identifier."""
        return "openmetadata"

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Declare supported OpenMetadata capabilities."""
        return self._CAPABILITIES

    async def test_connection(self) -> MetadataConnectionTestResult:
        """Ping OpenMetadata `/system/version` and measure latency."""
        start = time.perf_counter()
        try:
            payload = await self.client.get_system_version()
        except MetadataConnectionError as exc:
            latency_ms = round((time.perf_counter() - start) * 1000, 2)
            raise MetadataConnectionError(str(exc)) from exc
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return MetadataConnectionTestResult(
            ok=True,
            provider=self.provider_name,
            latency_ms=latency_ms,
            version=str(payload.get("version") or "unknown"),
        )

    async def search_assets(
        self,
        query: str,
        asset_type: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> list[MetadataAsset]:
        """Search OpenMetadata tables/views and normalize hits."""
        index = "table_search_index"
        payload = await self.client.search_entities(
            query=query,
            index=index,
            size=limit,
            from_offset=offset,
        )
        now = datetime.now(UTC)
        hits = (payload.get("hits") or {}).get("hits") or []
        results: list[MetadataAsset] = []
        for hit in hits:
            source = hit.get("_source") if isinstance(hit, dict) and "_source" in hit else hit
            if not isinstance(source, dict):
                continue
            asset = normalize_openmetadata_asset(source, retrieved_at=now)
            if asset_type and asset.type != asset_type:
                continue
            results.append(asset)
        return results

    async def _fetch_raw_table(self, asset_id: str) -> dict[str, Any]:
        cleaned = asset_id.removeprefix("openmetadata:")
        if _is_uuid(cleaned):
            return await self.client.get_table_by_id(cleaned)
        if cleaned.count(".") >= 3:
            return await self.client.get_table_by_name(cleaned)

        # Resolve canonical <schema>.<table> via search
        matches = await self.search_assets(cleaned, limit=10)
        target_norm = normalize_qualified_name(cleaned)
        for match in matches:
            if match.qualified_name == target_norm:
                return await self.client.get_table_by_id(match.provider_asset_id)
        raise AssetNotFoundError(f"OpenMetadata asset '{asset_id}' not found")

    async def get_asset(self, asset_id: str) -> MetadataAsset:
        """Retrieve a single OpenMetadata asset by UUID, FQN, or canonical name."""
        raw = await self._fetch_raw_table(asset_id)
        return normalize_openmetadata_asset(raw, retrieved_at=datetime.now(UTC))

    async def get_schema(self, asset_id: str) -> list[SchemaField]:
        """Return normalized column schema fields for an OpenMetadata table."""
        return (await self.get_asset(asset_id)).schema_fields

    async def get_owners(self, asset_id: str) -> list[Owner]:
        """Return owner teams/users for an OpenMetadata table."""
        return (await self.get_asset(asset_id)).owners

    async def get_glossary_terms(self, query: str | None = None) -> list[GlossaryTerm]:
        """Retrieve glossary terms, optionally filtered by substring query."""
        raw_terms = await self.client.list_glossary_terms()
        now = datetime.now(UTC)
        terms = [normalize_openmetadata_glossary_term(item, retrieved_at=now) for item in raw_terms]
        if query:
            needle = query.strip().lower()
            terms = [
                t
                for t in terms
                if needle in t.name.lower()
                or (t.description and needle in t.description.lower())
                or (t.fully_qualified_name and needle in t.fully_qualified_name.lower())
            ]
        return terms

    async def get_lineage(self, asset_id: str, depth: int = 2) -> LineageGraph:
        """Fetch upstream and downstream lineage graph for an OpenMetadata table."""
        root = await self.get_asset(asset_id)
        fqn = str(root.raw.get("fullyQualifiedName") or root.qualified_name)
        payload = await self.client.get_lineage(
            fqn=fqn,
            entity_type="table",
            upstream_depth=depth,
            downstream_depth=depth,
        )
        return normalize_openmetadata_lineage(
            root_asset=root,
            payload=payload,
            retrieved_at=datetime.now(UTC),
        )

    async def get_quality_status(self, asset_id: str) -> QualityStatus:
        """Fetch test case results for an OpenMetadata table."""
        asset = await self.get_asset(asset_id)
        fqn = str(asset.raw.get("fullyQualifiedName") or asset.qualified_name)
        payload = await self.client.list_test_cases(fqn)
        return normalize_openmetadata_quality(
            asset_id=asset.id,
            payload=payload,
            retrieved_at=datetime.now(UTC),
        )

    async def close(self) -> None:
        """Close the underlying OpenMetadata HTTP client."""
        await self.client.close()
