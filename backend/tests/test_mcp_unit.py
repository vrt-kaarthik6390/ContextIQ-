"""Unit and mock-MCP-server tests for McpClientManager, permissions, and fallback."""

from __future__ import annotations

import logging
import sys

import pytest

from app.mcp.client_manager import McpClientManager
from app.mcp.exceptions import McpConnectionError, McpPermissionDenied, McpToolError
from app.mcp.models import McpServerRuntimeConfig
from app.mcp.normalizer import require_json_dict
from app.mcp.permissions import check_tool_permission
from app.metadata.base.adapter import MetadataConnectionError, UnsupportedOperation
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
from app.metadata.providers.datahub.adapter import DataHubAdapter
from app.metadata.providers.datahub.client import DataHubClient
from app.metadata.providers.datahub.mcp_adapter import DataHubMcpAdapter
from app.metadata.providers.fallback import FallbackMetadataAdapter
from app.metadata.providers.openmetadata.mcp_adapter import OpenMetadataMcpAdapter
from tests.fixtures.datahub_fixtures import build_datahub_mock_transport


def _mock_server_config(
    server_id: str = "mock-1",
    allowed_tools: list[str] | None = None,
    denied_tools: list[str] | None = None,
    timeout_seconds: float = 5.0,
) -> McpServerRuntimeConfig:
    return McpServerRuntimeConfig(
        id=server_id,
        name="mock-mcp",
        transport="stdio",
        command=sys.executable,
        args=["-m", "tests.fixtures.mock_mcp_server"],
        auth_type="none",
        auth_token="super-secret-mcp-token",
        timeout_seconds=timeout_seconds,
        enabled=True,
        allowed_tools=allowed_tools
        if allowed_tools is not None
        else [
            "search_metadata",
            "get_entity_details",
            "get_entity_lineage",
            "search",
            "get_entities",
            "get_lineage",
            "slow_tool",
            "crash_tool",
            "malformed_tool",
        ],
        denied_tools=denied_tools or [],
    )


def test_mcp_permissions_deny_by_default_and_block_writes() -> None:
    """Allowlist enforces deny-by-default and rejects mutating tool names."""
    check_tool_permission("s1", "search_metadata", allowed_tools=["search_metadata"])

    with pytest.raises(McpPermissionDenied):
        check_tool_permission("s1", "search_metadata", allowed_tools=[])

    with pytest.raises(McpPermissionDenied):
        check_tool_permission(
            "s1",
            "search_metadata",
            allowed_tools=["search_metadata"],
            denied_tools=["search_metadata"],
        )

    with pytest.raises(McpPermissionDenied):
        check_tool_permission(
            "s1",
            "create_entity",
            allowed_tools=["create_entity"],
        )


async def test_mock_mcp_discovery_cache_and_metadata_adapters() -> None:
    """Discover tools with TTL cache and run OpenMetadata & DataHub MCP adapters."""
    manager = McpClientManager(tool_cache_ttl_seconds=60.0)
    cfg = _mock_server_config()
    try:
        tools = await manager.list_tools(cfg)
        names = {t.name for t in tools}
        assert {"search_metadata", "get_entity_details", "get_entity_lineage", "search"}.issubset(
            names
        )
        create_info = next(t for t in tools if t.name == "create_entity")
        assert create_info.allowed is False

        # Second call hits cache
        cached = await manager.list_tools(cfg)
        assert cached is tools

        om_mcp = OpenMetadataMcpAdapter(manager, cfg)
        om_hits = await om_mcp.search_assets("monthly_active_users")
        assert len(om_hits) == 1
        assert om_hits[0].qualified_name == "analytics.monthly_active_users"
        assert om_hits[0].retrieval_path == "mcp"
        assert om_hits[0].raw["_retrieval_path"] == "mcp"

        om_details = await om_mcp.get_asset("analytics.monthly_active_users")
        assert om_details.owners[0].name == "Analytics Team"
        assert om_details.retrieval_path == "mcp"

        om_lineage = await om_mcp.get_lineage("analytics.monthly_active_users")
        assert any(
            e.source_qualified_name == "analytics.fact_user_activity" for e in om_lineage.edges
        )
        assert om_lineage.retrieval_path == "mcp"

        dh_mcp = DataHubMcpAdapter(manager, cfg)
        dh_hits = await dh_mcp.search_assets("monthly_active_users")
        assert dh_hits[0].provider == "datahub"
        assert dh_hits[0].retrieval_path == "mcp"
        dh_lineage = await dh_mcp.get_lineage("analytics.monthly_active_users")
        assert dh_lineage.retrieval_path == "mcp"
    finally:
        await manager.close_all()


async def test_mock_mcp_timeout_crash_reconnect_malformed_and_audit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Timeout, mid-session crash + reconnect, malformed JSON, and secret-free audit logs."""
    caplog.set_level(logging.INFO)
    manager = McpClientManager()
    slow_cfg = _mock_server_config(server_id="slow-1", timeout_seconds=5.0)
    try:
        with pytest.raises(McpToolError, match="timed out"):
            await manager.invoke_tool(
                slow_cfg,
                "slow_tool",
                {"delay_seconds": 3.0},
                timeout_seconds=0.35,
            )

        normal_cfg = _mock_server_config(server_id="crash-1", timeout_seconds=5.0)
        # Crash mid-session (crash_tool calls os._exit(1) on first call)
        with pytest.raises(McpConnectionError):
            await manager.invoke_tool(normal_cfg, "crash_tool", {}, max_retries=0)

        # Next call automatically reconnects cleanly
        ok_res = await manager.invoke_tool(
            normal_cfg,
            "search_metadata",
            {"query": "monthly_active_users"},
        )
        assert ok_res.data["total"] == 1

        # Malformed JSON payload triggers McpToolError when structured object required
        bad_res = await manager.invoke_tool(normal_cfg, "malformed_tool", {})
        with pytest.raises(McpToolError, match="Malformed"):
            require_json_dict(bad_res)

        # Write / non-allowlisted tool raises McpPermissionDenied
        with pytest.raises(McpPermissionDenied):
            await manager.invoke_tool(normal_cfg, "create_entity", {"name": "hack"})

        # Verify token never appears in logs
        assert "super-secret-mcp-token" not in caplog.text
    finally:
        await manager.close_all()


async def test_fallback_metadata_adapter_records_mcp_and_native_provenance() -> None:
    """FallbackMetadataAdapter tries MCP first and records provenance on fallback."""

    class FailingMcpAdapter(OpenMetadataMcpAdapter):
        @property
        def capabilities(self) -> ProviderCapabilities:
            return ProviderCapabilities(
                search=True,
                assets=True,
                schema=True,
                owners=True,
                glossary=True,
                lineage=True,
                quality=False,
                mcp_available=True,
            )

        async def search_assets(
            self,
            query: str,
            asset_type: str | None = None,
            limit: int = 25,
            offset: int = 0,
        ) -> list[MetadataAsset]:
            raise MetadataConnectionError("Simulated MCP outage")

        async def get_asset(self, asset_id: str) -> MetadataAsset:
            raise MetadataConnectionError("Simulated MCP outage")

        async def get_lineage(self, asset_id: str, depth: int = 2) -> LineageGraph:
            raise UnsupportedOperation("Not supported")

        async def get_glossary_terms(self, query: str | None = None) -> list[GlossaryTerm]:
            raise MetadataConnectionError("Simulated MCP outage")

        async def get_owners(self, asset_id: str) -> list[Owner]:
            raise MetadataConnectionError("Simulated MCP outage")

        async def get_schema(self, asset_id: str) -> list[SchemaField]:
            raise MetadataConnectionError("Simulated MCP outage")

        async def test_connection(self) -> MetadataConnectionTestResult:
            raise MetadataConnectionError("Simulated MCP outage")

        async def get_quality_status(self, asset_id: str) -> QualityStatus:
            raise UnsupportedOperation("No quality")

    manager = McpClientManager()
    cfg = _mock_server_config(server_id="fb-mock")
    try:
        native_dh = DataHubAdapter(
            DataHubClient(
                base_url="http://datahub.mock",
                token="mock",
                transport=build_datahub_mock_transport(),
            )
        )
        # Case 1: Working MCP primary -> provenance says mcp
        working_hybrid = FallbackMetadataAdapter(
            primary=DataHubMcpAdapter(manager, cfg),
            fallback=native_dh,
        )
        mcp_hits = await working_hybrid.search_assets("monthly_active_users")
        assert mcp_hits[0].retrieval_path == "mcp"
        assert mcp_hits[0].raw["_retrieval_path"] == "mcp"

        # Case 2: Failing MCP primary -> falls back to native and records native provenance
        failing_hybrid = FallbackMetadataAdapter(
            primary=FailingMcpAdapter(manager, cfg),
            fallback=native_dh,
        )
        native_hits = await failing_hybrid.search_assets("monthly_active_users")
        assert native_hits[0].retrieval_path == "native"
        assert native_hits[0].raw["_retrieval_path"] == "native"
        assert native_hits[0].raw["_fallback_reason"] == "MetadataConnectionError"

        conn_res = await failing_hybrid.test_connection()
        assert conn_res.ok is True
        assert conn_res.detail is not None and "via native" in conn_res.detail
    finally:
        await manager.close_all()
