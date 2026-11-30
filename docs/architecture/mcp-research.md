# MCP Integration Research Notes (Phase 3)

- **Date:** 2026-11-30
- **Purpose:** Record verified facts vs. unverified assumptions for the MCP Python SDK, OpenMetadata MCP Server, and DataHub MCP Server before implementing `backend/app/mcp/`.

---

## 1. Official MCP Python SDK (`mcp`)

- **Verified PyPI Version:** `mcp==2.3.0` (`mcp-types==2.3.0`), requires Python `>=3.10`, updated `2026-10-02`.
- **Verified Client Transports & APIs (inspected directly in `.venv` `mcp==2.3.0` source):**
  - `mcp.ClientSession(read_stream, write_stream)` -> `await session.initialize()`, `await session.list_tools()`, `await session.call_tool(name, arguments)`.
  - **Stdio (`mcp.client.stdio.stdio_client`):** takes `StdioServerParameters(command, args, env)` and yields `(read_stream, write_stream)`.
  - **Streamable HTTP (`mcp.client.streamable_http.streamable_http_client`):** takes `(url, *, http_client: httpx2.AsyncClient | None = None, terminate_on_close: bool = True)`. Note: in `mcp==2.3.0` (v2 SDK), it yields a **2-tuple `(read_stream, write_stream)`**, unlike v1 examples that yielded 3 items. Custom auth headers/timeouts are passed via `httpx2.AsyncClient`.
  - **SSE (`mcp.client.sse.sse_client`):** takes `(url, headers=..., timeout=..., sse_read_timeout=...)` and yields `(read_stream, write_stream)`.
  - **SDK v2 model attribute names (verified at runtime):** `Tool.input_schema` (snake_case) and `CallToolResult.is_error`, `CallToolResult.content`, `CallToolResult.structured_content`.
  - **Server helper (for test harness):** `mcp.server.MCPServer` with `@server.tool()` and `server.run(transport="stdio")`.
  - **Task-group lifecycle constraint (verified in source):** `stdio_client`, `streamable_http_client`, and `sse_client` wrap `anyio.create_task_group()` internally, so enter and exit MUST occur within the same asyncio task (handled in ContextIQ via a dedicated per-session runner task).

---

## 2. OpenMetadata MCP Server (`openmetadata_server:2.1.1`)

- **Verified Live Against Local Container (`http://localhost:8585`):**
  - **Endpoint:** `POST http://localhost:8585/mcp` (inside Docker network: `http://openmetadata-server:8585/mcp`). `/api/v1/mcp` and `/mcp/sse` returned HTTP `404`/`405`.
  - **Transport:** Streamable HTTP (`protocolVersion: 2025-03-26`, `serverInfo: {"name": "openmetadata-mcp-server", "version": "1.0.0"}`).
  - **Authentication:** `Authorization: Bearer <ingestion-bot-jwt-token>` works directly on `/mcp`.
  - **Verified Discovered Tools (17 total via `session.list_tools()`):**
    - *Read-only tools:* `company_context`, `search_metadata`, `semantic_search`, `get_entity_details`, `get_persona_context`, `get_user_context`, `find_context`, `get_concept_context`, `describe_entity_type`, `get_entity_lineage`, `get_test_definitions`, `root_cause_analysis`, `ontology_describe`.
    - *Write/mutation tools (excluded from Phase 3 allowlist):* `create_entity`, `patch_entity`, `create_lineage`, `create_test_case`.
  - **Verified Live Tool Calls & Shapes:**
    - `search_metadata(query, entityType, ...)` returns JSON `{total, results: [{name, displayName, entityType, fullyQualifiedName, description, owners: [str], tags: [str], tableType, columnNames}]}`.
    - `get_entity_details(entityType, fqn, fields)` returns full table JSON (`id`, `name`, `fullyQualifiedName`, `columns`, `owners`, `tags`, `databaseSchema`, `schemaDefinition`).
    - `get_entity_lineage(entityType, fqn, upstreamDepth, downstreamDepth)` returns `{root, rootId, rootType, upstream: [{fromFQN, toFQN, fromName, toName, ...}], downstream: [...]}`.
    - `get_test_definitions` returns test definition catalog entries rather than per-table execution results; per-table quality results continue to use the native REST API (`/dataQuality/testCases`) via fallback.

---

## 3. DataHub MCP Server (`mcp-server-datahub`)

- **Status:** Documented from official Acryl DataHub docs/repository (`github.com/acryldata/mcp-server-datahub`); **NOT live-tested** in Phase 3 (DataHub stack is not run locally due to WSL2 RAM constraints).
- **Documented Transports & Auth:**
  - Local `stdio`: `uvx mcp-server-datahub` with `DATAHUB_GMS_URL` and `DATAHUB_GMS_TOKEN` env vars.
  - Remote Streamable HTTP (DataHub Cloud): `https://<tenant>/mcp` with OAuth 2.0 DCR or `Authorization: Bearer <PAT>`.
- **Documented Core Read-Only Tools (used by `DataHubMcpAdapter`, fixture/mock-tested):**
  - `search` (query string with Lucene/filter syntax)
  - `get_entities` (fetch entity metadata by URN list)
  - `list_schema_fields` (inspect dataset columns)
  - `get_lineage` (upstream/downstream dependencies)
  - `get_dataset_queries`, `get_lineage_paths_between`, `get_aspect_history`, `get_me`
- **Assumed / Unverified Details (marked explicitly until tested against a live DataHub instance):**
  - Exact JSON key nesting returned inside `CallToolResult.content` for `mcp-server-datahub` v0.x/1.x (`get_entities` and `get_lineage` text serialization format) is modeled from DataHub's GraphQL/MCP documentation and verified against our mock MCP server, not a live DataHub container.
