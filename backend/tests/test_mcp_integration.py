"""Live integration tests against OpenMetadata MCP (`/mcp`) and optional DataHub MCP."""

from __future__ import annotations

import os
import socket
from urllib.parse import urlparse

import pytest

from app.mcp.client_manager import McpClientManager
from app.mcp.exceptions import McpPermissionDenied
from app.mcp.models import McpServerRuntimeConfig
from app.metadata.providers.datahub.mcp_adapter import DataHubMcpAdapter
from app.metadata.providers.factory import DEFAULT_DH_MCP_TOOLS, DEFAULT_OM_MCP_TOOLS
from app.metadata.providers.fallback import FallbackMetadataAdapter
from app.metadata.providers.openmetadata.adapter import OpenMetadataAdapter
from app.metadata.providers.openmetadata.client import OpenMetadataClient
from app.metadata.providers.openmetadata.mcp_adapter import OpenMetadataMcpAdapter


def _is_tcp_reachable(url: str, timeout: float = 1.0) -> bool:
    parsed = urlparse(url)
    host = parsed.hostname or "localhost"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _om_mcp_url() -> str:
    explicit = os.getenv("OPENMETADATA_MCP_URL")
    if explicit:
        return explicit
    api_url = os.getenv("OPENMETADATA_URL", "http://localhost:8585/api").rstrip("/")
    base = (
        api_url[:-7]
        if api_url.endswith("/api/v1")
        else (api_url[:-4] if api_url.endswith("/api") else api_url)
    )
    return f"{base}/mcp"


@pytest.mark.integration
@pytest.mark.requires_openmetadata
async def test_live_openmetadata_mcp_and_fallback_to_native() -> None:
    """Connect to OpenMetadata `/mcp`, run tools, enforce allowlist, and test native fallback."""
    mcp_url = _om_mcp_url()
    token = os.getenv("OPENMETADATA_JWT_TOKEN", "")
    if not token or not _is_tcp_reachable(mcp_url):
        pytest.skip("OpenMetadata MCP is unreachable or OPENMETADATA_JWT_TOKEN is unset")

    manager = McpClientManager()
    cfg = McpServerRuntimeConfig(
        id="live-om-mcp",
        name="openmetadata-live",
        transport="streamable_http",
        url=mcp_url,
        auth_type="bearer",
        auth_token=token,
        timeout_seconds=15.0,
        enabled=True,
        allowed_tools=DEFAULT_OM_MCP_TOOLS,
    )
    native = OpenMetadataAdapter(
        OpenMetadataClient(
            base_url=os.getenv("OPENMETADATA_URL", "http://localhost:8585/api"),
            jwt_token=token,
        )
    )
    hybrid = FallbackMetadataAdapter(
        primary=OpenMetadataMcpAdapter(manager, cfg),
        fallback=native,
    )

    try:
        tools = await manager.list_tools(cfg)
        tool_names = {t.name for t in tools}
        assert {"search_metadata", "get_entity_details", "get_entity_lineage"}.issubset(tool_names)

        # Write tool is NOT allowlisted
        with pytest.raises(McpPermissionDenied):
            await manager.invoke_tool(cfg, "create_entity", {"name": "blocked"})

        # Search + details + lineage served via MCP
        hits = await hybrid.search_assets("monthly_active_users")
        mau_hit = next(h for h in hits if h.qualified_name == "analytics.monthly_active_users")
        assert mau_hit.retrieval_path == "mcp"
        assert mau_hit.raw["_retrieval_path"] == "mcp"

        mau = await hybrid.get_asset("analytics.monthly_active_users")
        assert mau.retrieval_path == "mcp"
        assert any(o.name == "Analytics Team" for o in mau.owners)
        assert any(t.name == "Active User" for t in mau.glossary_terms)

        lineage = await hybrid.get_lineage("analytics.monthly_active_users", depth=2)
        assert lineage.retrieval_path == "mcp"
        assert any(e.source_qualified_name == "analytics.fact_user_activity" for e in lineage.edges)

        # Quality falls back automatically to native REST API
        quality = await hybrid.get_quality_status("analytics.monthly_active_users")
        assert quality.raw["_retrieval_path"] == "native"
    finally:
        await hybrid.close()
        await manager.close_all()


@pytest.mark.integration
async def test_optional_live_datahub_mcp() -> None:
    """Optional live DataHub MCP test; skipped unless DATAHUB_MCP_URL & token are set."""
    url = os.getenv("DATAHUB_MCP_URL", "")
    token = os.getenv("DATAHUB_GMS_TOKEN", "")
    if not url or not token:
        pytest.skip("DATAHUB_MCP_URL and DATAHUB_GMS_TOKEN not set; skipping live DataHub MCP test")

    manager = McpClientManager()
    cfg = McpServerRuntimeConfig(
        id="live-dh-mcp",
        name="datahub-live",
        transport="streamable_http",
        url=url,
        auth_type="bearer",
        auth_token=token,
        allowed_tools=DEFAULT_DH_MCP_TOOLS,
    )
    adapter = DataHubMcpAdapter(manager, cfg)
    try:
        res = await adapter.test_connection()
        assert res.ok is True
    finally:
        await manager.close_all()
