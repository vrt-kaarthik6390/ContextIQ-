"""OpenMetadata MetadataAdapter backed by OpenMetadata's native MCP server (`/mcp`)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from app.mcp.client_manager import McpClientManager
from app.mcp.exceptions import McpError
from app.mcp.models import McpServerRuntimeConfig
from app.mcp.normalizer import (
    normalize_om_mcp_entity_details,
    normalize_om_mcp_lineage,
    normalize_om_mcp_search_hit,
    require_json_dict,
)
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
    normalize_openmetadata_glossary_term,
    normalize_qualified_name,
)


def _is_uuid(val: str) -> bool:
    try:
        uuid.UUID(val)
        return True
    except ValueError:
        return False


class OpenMetadataMcpAdapter(MetadataAdapter):
    """MetadataAdapter using OpenMetadata's Streamable HTTP `/mcp` server via McpClientManager."""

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
        """Return canonical OpenMetadata provider identifier."""
        return "openmetadata"

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Declare capabilities supported through OpenMetadata's MCP tools."""
        return self._CAPABILITIES

    async def test_connection(self) -> MetadataConnectionTestResult:
        """Test OpenMetadata MCP handshake and tool discovery."""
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
        """Search OpenMetadata tables/views via `search_metadata` MCP tool."""
        try:
            res = await self.client_manager.invoke_tool(
                self.server_config,
                "search_metadata",
                {
                    "query": query or "*",
                    "entityType": "table",
                    "from": offset,
                    "size": min(limit, 50),
                },
            )
            payload = require_json_dict(res)
        except McpError as exc:
            raise MetadataConnectionError(str(exc)) from exc

        now = datetime.now(UTC)
        results: list[MetadataAsset] = []
        for hit in payload.get("results") or []:
            if not isinstance(hit, dict):
                continue
            asset = normalize_om_mcp_search_hit(hit, retrieved_at=now)
            if asset_type and asset.type != asset_type:
                continue
            results.append(asset)
        return results

    async def _resolve_fqn(self, asset_id: str) -> str:
        cleaned = asset_id.removeprefix("openmetadata:")
        if cleaned.count(".") >= 3 and not _is_uuid(cleaned):
            return cleaned

        # Search via MCP to locate matching FQN
        search_q = cleaned if not _is_uuid(cleaned) else "*"
        matches = await self.search_assets(search_q, limit=50)
        target_norm = normalize_qualified_name(cleaned)
        for m in matches:
            fqn = str(m.raw.get("fullyQualifiedName") or m.provider_asset_id)
            if m.provider_asset_id == cleaned or m.qualified_name == target_norm:
                return fqn
        raise AssetNotFoundError(f"OpenMetadata MCP asset '{asset_id}' not found")

    async def get_asset(self, asset_id: str) -> MetadataAsset:
        """Retrieve full asset details via `get_entity_details` MCP tool."""
        fqn = await self._resolve_fqn(asset_id)
        try:
            res = await self.client_manager.invoke_tool(
                self.server_config,
                "get_entity_details",
                {
                    "entityType": "table",
                    "fqn": fqn,
                    "fields": "columns,owners,tags,domains,dataModel,tableConstraints",
                },
            )
            payload = require_json_dict(res)
        except McpError as exc:
            raise MetadataConnectionError(str(exc)) from exc

        if not payload or payload.get("code") == 404:
            raise AssetNotFoundError(f"OpenMetadata MCP asset '{asset_id}' not found")
        return normalize_om_mcp_entity_details(payload, retrieved_at=datetime.now(UTC))

    async def get_schema(self, asset_id: str) -> list[SchemaField]:
        """Return normalized schema fields via MCP `get_entity_details`."""
        return (await self.get_asset(asset_id)).schema_fields

    async def get_owners(self, asset_id: str) -> list[Owner]:
        """Return asset owners via MCP `get_entity_details`."""
        return (await self.get_asset(asset_id)).owners

    async def get_glossary_terms(self, query: str | None = None) -> list[GlossaryTerm]:
        """Search glossary terms via MCP `search_metadata` (`entityType='glossaryTerm'`)."""
        try:
            res = await self.client_manager.invoke_tool(
                self.server_config,
                "search_metadata",
                {
                    "query": query or "*",
                    "entityType": "glossaryTerm",
                    "size": 50,
                },
            )
            payload = require_json_dict(res)
        except McpError as exc:
            raise MetadataConnectionError(str(exc)) from exc

        now = datetime.now(UTC)
        terms: list[GlossaryTerm] = []
        for hit in payload.get("results") or []:
            if not isinstance(hit, dict):
                continue
            term = normalize_openmetadata_glossary_term(hit, retrieved_at=now)
            term.raw = {**term.raw, "_retrieval_path": "mcp"}
            terms.append(term)
        return terms

    async def get_lineage(self, asset_id: str, depth: int = 2) -> LineageGraph:
        """Fetch upstream and downstream lineage via MCP `get_entity_lineage`."""
        root = await self.get_asset(asset_id)
        fqn = str(root.raw.get("fullyQualifiedName") or root.qualified_name)
        try:
            res = await self.client_manager.invoke_tool(
                self.server_config,
                "get_entity_lineage",
                {
                    "entityType": "table",
                    "fqn": fqn,
                    "upstreamDepth": depth,
                    "downstreamDepth": depth,
                },
            )
            payload: dict[str, Any] = require_json_dict(res)
        except McpError as exc:
            raise MetadataConnectionError(str(exc)) from exc

        return normalize_om_mcp_lineage(
            root_asset=root,
            payload=payload,
            retrieved_at=datetime.now(UTC),
        )

    async def get_quality_status(self, asset_id: str) -> QualityStatus:
        """Raise UnsupportedOperation so FallbackMetadataAdapter routes quality to REST API."""
        raise UnsupportedOperation(
            "OpenMetadataMcpAdapter delegates per-table quality results to native REST API"
        )
