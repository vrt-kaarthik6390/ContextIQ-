# MCP Integration Architecture (Phase 3)

ContextIQ integrates the Model Context Protocol (MCP) as an optional, capability-checked transport layer (`backend/app/mcp/`) while always preserving native REST/GraphQL/local-registry fallbacks (`FallbackMetadataAdapter`).

## Architecture Overview

1. **Persistence (`mcp_servers` table):** `McpServer` stores transport (`stdio`, `sse`, `streamable_http`), endpoint/command config, Fernet-encrypted credentials (`encrypted_credentials`), timeouts, and per-server `allowed_tools` / `denied_tools`.
2. **`McpClientManager` (`app/mcp/client_manager.py`):**
   - Owns per-server `_ManagedSession` asyncio tasks so AnyIO transport context managers (`stdio_client`, `streamable_http_client`, `sse_client`) and `ClientSession` enter and exit cleanly inside the same task.
   - Lazy connection initialization with exponential backoff, health checks (`test_connection`), TTL-cached tool discovery (`list_tools`), bounded timeouts, and transient-only retries (reconnecting cleanly if a server crashes mid-session).
   - Typed errors: `McpConnectionError`, `McpToolError`, `McpPermissionDenied`.
3. **Hybrid Metadata Adapters & Provenance:**
   - `OpenMetadataMcpAdapter` (`app/metadata/providers/openmetadata/mcp_adapter.py`): live-tested against OpenMetadata `2.1.1` `/mcp` (`search_metadata`, `get_entity_details`, `get_entity_lineage`).
   - `DataHubMcpAdapter` (`app/metadata/providers/datahub/mcp_adapter.py`): implemented against `mcp-server-datahub` tool contracts (`search`, `get_entities`, `get_lineage`); mock-server tested, **NOT live-tested**.
   - `FallbackMetadataAdapter` (`app/metadata/providers/fallback.py`): tries MCP primary first and automatically falls back to the native adapter on `UnsupportedOperation`, `MetadataConnectionError`, or `McpError`, stamping `retrieval_path` (`"mcp"` or `"native"`) and `raw["_retrieval_path"]`.

## Security Model

- **Deny-by-Default Allowlist:** `check_tool_permission()` rejects any tool not explicitly listed in `allowed_tools`, rejects any tool in `denied_tools`, and blocks write/mutation prefixes (`create_`, `patch_`, `update_`, `delete_`, `remove_`, `add_`, `set_`, `save_`, `drop_`, `insert_`, `write_`, `upsert_`).
- **Encrypted Credentials:** Tokens, custom headers, and secret env vars are encrypted at rest via `SecretsCipher` (Fernet) and never returned by `/api/v1/mcp/servers` or logged.
- **Admin Invocation Guard:** `POST /api/v1/mcp/servers/{id}/tools/{tool}/invoke` enforces `X-ContextIQ-Role: admin` as a Phase 3 placeholder guard (full RBAC arrives in Phase 9).
- **Secret-Free Audit Logging:** Every invocation logs `server`, `tool`, `arg_keys` (keys only, never values), `duration_ms`, and `outcome`.

## Adding an MCP Server

1. Register the server via `POST /api/v1/mcp/servers` with explicit read-only `allowed_tools`.
2. Verify connectivity and inspect discovered tools via `POST /api/v1/mcp/servers/{id}/test` and `GET /api/v1/mcp/servers/{id}/tools`.
3. Optionally attach `"mcp_url"` (e.g., `"http://openmetadata-server:8585/mcp"`) to a metadata provider's `options` so `MetadataProviderFactory` automatically enables `FallbackMetadataAdapter`.

See [MCP Research Notes](mcp-research.md) for verified vs. assumed capabilities across OpenMetadata, DataHub, and the `mcp==2.3.0` Python SDK.
