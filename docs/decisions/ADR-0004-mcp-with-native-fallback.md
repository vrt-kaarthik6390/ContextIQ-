# ADR-0004: Model Context Protocol (MCP) as Optional Transport with Native API Fallback

- **Status:** Accepted
- **Date:** 2026-12-06

## Context
ContextIQ integrates with metadata catalogs (OpenMetadata, DataHub) and external tools over Model Context Protocol (`mcp`), while enterprise deployments vary widely in MCP server readiness.

## Decision
Treat MCP as an optional transport wrapped inside `FallbackMetadataAdapter`, never as a single point of failure: every catalog capability maintains a deterministic native REST/GraphQL client (`OpenMetadataClient`, `DataHubClient`) and a zero-external-dependency `LocalRegistryAdapter`.

## Rationale & Tradeoffs
- **Resilience:** When an MCP server crashes, times out, lacks a required tool, or denies access under ContextIQ's deny-by-default tool allowlist, `FallbackMetadataAdapter` falls back seamlessly to native APIs and records `retrieval_path="native"` vs `"mcp"` in `cg_provenance`.
- **Uniform normalization:** Both transports emit normalized `NormalizedAsset` / `NormalizedLineage` objects, shielding LangGraph nodes and governance rules from vendor schemas.
