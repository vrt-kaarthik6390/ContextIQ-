"""Normalization of MCP CallToolResult payloads into ContextIQ models or ToolResult."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from mcp.types import CallToolResult

from app.database.base.types import normalize_vendor_type
from app.mcp.exceptions import McpToolError
from app.mcp.models import ToolResult
from app.metadata.base.models import (
    GlossaryTerm,
    LineageEdge,
    LineageGraph,
    MetadataAsset,
    Owner,
    SchemaField,
)
from app.metadata.normalization.asset_normalizer import (
    normalize_datahub_asset,
    normalize_openmetadata_asset,
    normalize_qualified_name,
)


def parse_mcp_tool_content(result: CallToolResult) -> tuple[str, Any | None, dict[str, Any]]:
    """Extract text, parsed JSON (if valid), and raw dict from an MCP CallToolResult."""
    text_parts: list[str] = []
    for block in result.content:
        text_val = getattr(block, "text", None)
        if isinstance(text_val, str):
            text_parts.append(text_val)

    combined_text = "\n".join(text_parts).strip()
    parsed_data: Any | None = result.structured_content
    malformed_json = False

    if (
        isinstance(parsed_data, dict)
        and set(parsed_data.keys()) == {"result"}
        and isinstance(parsed_data["result"], str)
    ):
        inner = parsed_data["result"].strip()
        if inner.startswith(("{", "[")):
            try:
                parsed_data = json.loads(inner)
            except json.JSONDecodeError:
                parsed_data = None
                malformed_json = True

    if parsed_data is None and combined_text.startswith(("{", "[")):
        try:
            parsed_data = json.loads(combined_text)
        except json.JSONDecodeError:
            malformed_json = True

    raw_payload: dict[str, Any] = {
        "is_error": bool(result.is_error),
        "text": combined_text,
        "structured_content": result.structured_content,
        "malformed_json": malformed_json,
    }
    return combined_text, parsed_data, raw_payload


def to_tool_result(
    server_name: str,
    tool_name: str,
    raw_result: CallToolResult,
    elapsed_ms: float,
    invoked_at: datetime | None = None,
) -> ToolResult:
    """Convert a raw MCP CallToolResult into a typed generic ToolResult."""
    ts = invoked_at or datetime.now(UTC)
    text, parsed_data, raw_payload = parse_mcp_tool_content(raw_result)
    return ToolResult(
        server_name=server_name,
        tool_name=tool_name,
        is_error=bool(raw_result.is_error),
        text=text,
        data=parsed_data,
        raw=raw_payload,
        elapsed_ms=elapsed_ms,
        invoked_at=ts,
    )


def require_json_dict(result: ToolResult) -> dict[str, Any]:
    """Ensure a ToolResult contains a valid JSON object payload."""
    if result.raw.get("malformed_json") or not isinstance(result.data, dict):
        raise McpToolError(
            f"Malformed or non-object JSON response from MCP tool '{result.tool_name}'"
        )
    return result.data


def normalize_om_mcp_search_hit(
    hit: dict[str, Any],
    retrieved_at: datetime | None = None,
) -> MetadataAsset:
    """Normalize an OpenMetadata MCP `search_metadata` result item into MetadataAsset."""
    ts = retrieved_at or datetime.now(UTC)
    fqn = str(hit.get("fullyQualifiedName") or hit.get("name") or "")
    table_type_raw = str(hit.get("tableType") or hit.get("entityType") or "table").lower()
    if "materialized" in table_type_raw and "view" in table_type_raw:
        norm_type = "materialized_view"
    elif "view" in table_type_raw:
        norm_type = "view"
    else:
        norm_type = "table"

    owners: list[Owner] = []
    for item in hit.get("owners") or []:
        if isinstance(item, str) and item:
            owners.append(Owner(name=item, display_name=item, type="team"))
        elif isinstance(item, dict) and (item.get("name") or item.get("displayName")):
            owners.append(
                Owner(
                    id=str(item["id"]) if item.get("id") else None,
                    name=str(item.get("name") or item.get("displayName")),
                    display_name=item.get("displayName"),
                    type="user" if item.get("type") == "user" else "team",
                )
            )

    tags: list[str] = []
    glossary_terms: list[GlossaryTerm] = []
    for item in hit.get("tags") or []:
        tag_fqn = (
            str(item.get("tagFQN") or item.get("name") or "")
            if isinstance(item, dict)
            else str(item)
        )
        if not tag_fqn:
            continue
        if "." in tag_fqn and not tag_fqn.startswith(("PII.", "Tier.")):
            glossary_name, term_name = tag_fqn.split(".", 1)
            glossary_terms.append(
                GlossaryTerm(
                    name=term_name,
                    fully_qualified_name=tag_fqn,
                    glossary_name=glossary_name,
                    provider="openmetadata",
                    provider_asset_id=tag_fqn,
                    retrieved_at=ts,
                    raw={"tagFQN": tag_fqn, "_retrieval_path": "mcp"},
                )
            )
        else:
            tags.append(tag_fqn)

    fields: list[SchemaField] = []
    for idx, col_name in enumerate(hit.get("columnNames") or [], start=1):
        fields.append(
            SchemaField(
                name=str(col_name),
                data_type="unknown",
                normalized_type=normalize_vendor_type("postgres", "unknown"),
                nullable=True,
                ordinal=idx,
            )
        )

    provider_id = str(hit.get("id") or fqn)
    raw_copy = {**hit, "_retrieval_path": "mcp"}
    return MetadataAsset(
        id=f"openmetadata:{provider_id}",
        provider="openmetadata",
        provider_asset_id=provider_id,
        type=norm_type,
        name=str(hit.get("name") or fqn.split(".")[-1]),
        qualified_name=normalize_qualified_name(fqn),
        description=hit.get("description"),
        tags=tags,
        domain=hit.get("domain"),
        owners=owners,
        glossary_terms=glossary_terms,
        schema_fields=fields,
        retrieval_path="mcp",
        retrieved_at=ts,
        raw=raw_copy,
    )


def normalize_om_mcp_entity_details(
    payload: dict[str, Any],
    retrieved_at: datetime | None = None,
) -> MetadataAsset:
    """Normalize OpenMetadata MCP `get_entity_details` payload with MCP provenance."""
    asset = normalize_openmetadata_asset(payload, retrieved_at=retrieved_at)
    asset.retrieval_path = "mcp"
    asset.raw = {**asset.raw, "_retrieval_path": "mcp"}
    return asset


def normalize_om_mcp_lineage(
    root_asset: MetadataAsset,
    payload: dict[str, Any],
    retrieved_at: datetime | None = None,
) -> LineageGraph:
    """Normalize OpenMetadata MCP `get_entity_lineage` payload into LineageGraph."""
    ts = retrieved_at or datetime.now(UTC)
    nodes_by_fqn: dict[str, MetadataAsset] = {root_asset.qualified_name: root_asset}
    edges: list[LineageEdge] = []

    def _ensure_node(fqn: str, name: str, node_type: str) -> MetadataAsset:
        norm = normalize_qualified_name(fqn)
        if norm not in nodes_by_fqn:
            nodes_by_fqn[norm] = MetadataAsset(
                id=f"openmetadata:{fqn}",
                provider="openmetadata",
                provider_asset_id=fqn,
                type=node_type or "table",
                name=name or norm.split(".")[-1],
                qualified_name=norm,
                retrieval_path="mcp",
                retrieved_at=ts,
                raw={"fullyQualifiedName": fqn, "_retrieval_path": "mcp"},
            )
        return nodes_by_fqn[norm]

    for direction, key in (("upstream", "upstream"), ("downstream", "downstream")):
        for edge in payload.get(key) or []:
            from_fqn = str(edge.get("fromFQN") or "")
            to_fqn = str(edge.get("toFQN") or "")
            if not from_fqn or not to_fqn:
                continue
            src = _ensure_node(
                from_fqn,
                str(edge.get("fromName") or ""),
                str(edge.get("fromType") or "table"),
            )
            tgt = _ensure_node(
                to_fqn,
                str(edge.get("toName") or ""),
                str(edge.get("toType") or "table"),
            )
            edges.append(
                LineageEdge(
                    source_asset_id=src.id,
                    source_qualified_name=src.qualified_name,
                    target_asset_id=tgt.id,
                    target_qualified_name=tgt.qualified_name,
                    direction=direction,
                    column_mappings=[],
                    provider="openmetadata",
                    retrieved_at=ts,
                    raw={**edge, "_retrieval_path": "mcp"},
                )
            )

    return LineageGraph(
        root_asset_id=root_asset.id,
        root_qualified_name=root_asset.qualified_name,
        nodes=list(nodes_by_fqn.values()),
        edges=edges,
        provider="openmetadata",
        retrieval_path="mcp",
        retrieved_at=ts,
    )


def normalize_datahub_mcp_asset(
    payload: dict[str, Any],
    retrieved_at: datetime | None = None,
) -> MetadataAsset:
    """Normalize a DataHub MCP entity payload with MCP provenance."""
    asset = normalize_datahub_asset(payload, retrieved_at=retrieved_at)
    asset.retrieval_path = "mcp"
    asset.raw = {**asset.raw, "_retrieval_path": "mcp"}
    return asset
