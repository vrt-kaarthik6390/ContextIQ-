"""DataHub MetadataAdapter backed by the official DataHub MCP server (`mcp-server-datahub`).

Status: implemented against documented `mcp-server-datahub` tool contracts
(`search`, `get_entities`, `get_lineage`); tested with Mock MCP server, NOT live-tested.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.mcp.client_manager import McpClientManager
from app.mcp.exceptions import McpError
from app.mcp.models import McpServerRuntimeConfig
from app.mcp.normalizer import normalize_datahub_mcp_asset, require_json_dict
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
    normalize_datahub_glossary_term,
    normalize_qualified_name,
)
from app.metadata.normalization.lineage_normalizer import normalize_datahub_lineage


class DataHubMcpAdapter(MetadataAdapter):
    """DataHub MCP adapter (mock-server tested, NOT live-tested)."""

    _CAPABILITIES = ProviderCapabilities(
        search=True,
        assets=True,
        schema=True,
        owners=True,
        glossary=True,
        lineage=True,
        column_lineage=True,
        quality=False,
        mcp_available=True,
    )

    def __init__(
        self,
        client_manager: McpClientManager,
        server_config: McpServerRuntimeConfig,
    ) -> None:
        self.client_manager = client_manager
        self.server_config = server_config

    @property
    def provider_name(self) -> str:
        """Return canonical DataHub provider identifier."""
        return "datahub"

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Declare capabilities supported through DataHub's MCP tools."""
        return self._CAPABILITIES

    async def test_connection(self) -> MetadataConnectionTestResult:
        """Test DataHub MCP handshake and tool discovery."""
        try:
            res = await self.client_manager.test_connection(self.server_config)
        except McpError as exc:
            raise MetadataConnectionError(str(exc)) from exc
        return MetadataConnectionTestResult(
            ok=res.ok,
            provider=self.provider_name,
            latency_ms=res.latency_ms,
            version=str(res.server_info.get("version") or "mcp"),
        )

    async def search_assets(
        self,
        query: str,
        asset_type: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> list[MetadataAsset]:
        """Search DataHub datasets via `search` MCP tool."""
        try:
            res = await self.client_manager.invoke_tool(
                self.server_config,
                "search",
                {"query": query or "*", "num_results": limit, "offset": offset},
            )
            payload = require_json_dict(res)
        except McpError as exc:
            raise MetadataConnectionError(str(exc)) from exc

        now = datetime.now(UTC)
        results: list[MetadataAsset] = []
        raw_items = payload.get("searchResults") or payload.get("results") or []
        for item in raw_items:
            entity = item.get("entity") if isinstance(item, dict) and "entity" in item else item
            if not isinstance(entity, dict):
                continue
            asset = normalize_datahub_mcp_asset(entity, retrieved_at=now)
            if asset_type and asset.type != asset_type:
                continue
            results.append(asset)
        return results

    async def get_asset(self, asset_id: str) -> MetadataAsset:
        """Fetch DataHub entity details via `get_entities` MCP tool."""
        cleaned = asset_id.removeprefix("datahub:")
        urn = cleaned
        if not cleaned.startswith("urn:li:dataset:"):
            target_norm = normalize_qualified_name(cleaned)
            matches = await self.search_assets(cleaned, limit=25)
            matched = next((m for m in matches if m.qualified_name == target_norm), None)
            if matched is None:
                raise AssetNotFoundError(f"DataHub MCP asset '{asset_id}' not found")
            urn = matched.provider_asset_id

        try:
            res = await self.client_manager.invoke_tool(
                self.server_config,
                "get_entities",
                {"urns": [urn]},
            )
            payload = require_json_dict(res)
        except McpError as exc:
            raise MetadataConnectionError(str(exc)) from exc

        entities = payload.get("entities") or (
            [payload["dataset"]] if payload.get("dataset") else []
        )
        if not entities:
            raise AssetNotFoundError(f"DataHub MCP asset '{asset_id}' not found")
        return normalize_datahub_mcp_asset(entities[0], retrieved_at=datetime.now(UTC))

    async def get_schema(self, asset_id: str) -> list[SchemaField]:
        """Return normalized schema fields via DataHub MCP `get_entities`."""
        return (await self.get_asset(asset_id)).schema_fields

    async def get_owners(self, asset_id: str) -> list[Owner]:
        """Return owners via DataHub MCP `get_entities`."""
        return (await self.get_asset(asset_id)).owners

    async def get_glossary_terms(self, query: str | None = None) -> list[GlossaryTerm]:
        """Search glossary terms via DataHub MCP `search` (`entity_type='GLOSSARY_TERM'`)."""
        try:
            res = await self.client_manager.invoke_tool(
                self.server_config,
                "search",
                {"query": query or "*", "filters": {"entity_type": ["GLOSSARY_TERM"]}},
            )
            payload = require_json_dict(res)
        except McpError as exc:
            raise MetadataConnectionError(str(exc)) from exc

        now = datetime.now(UTC)
        terms: list[GlossaryTerm] = []
        for item in payload.get("searchResults") or payload.get("results") or []:
            entity = item.get("entity") if isinstance(item, dict) and "entity" in item else item
            if isinstance(entity, dict):
                term = normalize_datahub_glossary_term(entity, retrieved_at=now)
                term.raw = {**term.raw, "_retrieval_path": "mcp"}
                terms.append(term)
        return terms

    async def get_lineage(self, asset_id: str, depth: int = 2) -> LineageGraph:
        """Fetch upstream and downstream lineage via DataHub MCP `get_lineage`."""
        root = await self.get_asset(asset_id)
        try:
            res = await self.client_manager.invoke_tool(
                self.server_config,
                "get_lineage",
                {
                    "urn": root.provider_asset_id,
                    "upstream": True,
                    "downstream": True,
                    "max_hops": depth,
                },
            )
            payload: dict[str, Any] = require_json_dict(res)
        except McpError as exc:
            raise MetadataConnectionError(str(exc)) from exc

        graph = normalize_datahub_lineage(
            root_asset=root,
            upstream_payload={"searchAcrossLineage": payload.get("upstream") or {}},
            downstream_payload={"searchAcrossLineage": payload.get("downstream") or {}},
            retrieved_at=datetime.now(UTC),
        )
        graph.retrieval_path = "mcp"
        return graph

    async def get_quality_status(self, asset_id: str) -> QualityStatus:
        """Raise UnsupportedOperation since DataHub quality assertions are not supported."""
        raise UnsupportedOperation("Provider 'datahub' does not support 'get_quality_status'")
