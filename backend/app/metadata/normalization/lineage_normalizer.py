"""Lineage graph normalization across OpenMetadata and DataHub payloads."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.metadata.base.models import (
    ColumnLineageMapping,
    LineageEdge,
    LineageGraph,
    MetadataAsset,
)
from app.metadata.normalization.asset_normalizer import (
    normalize_datahub_asset,
    normalize_openmetadata_asset,
    normalize_qualified_name,
)


def normalize_openmetadata_lineage(
    root_asset: MetadataAsset,
    payload: dict[str, Any],
    retrieved_at: datetime | None = None,
) -> LineageGraph:
    """Normalize an OpenMetadata `/lineage/getLineage` response into LineageGraph."""
    ts = retrieved_at or datetime.now(UTC)

    # OpenMetadata 2.x returns nodes map or list plus upstreamEdges/downstreamEdges
    raw_nodes = payload.get("nodes") or {}
    node_list: list[dict[str, Any]] = []
    if isinstance(raw_nodes, dict):
        for entry in raw_nodes.values():
            if isinstance(entry, dict):
                entity = entry.get("entity") if "entity" in entry else entry
                if isinstance(entity, dict):
                    node_list.append(entity)
    elif isinstance(raw_nodes, list):
        for entry in raw_nodes:
            if isinstance(entry, dict):
                entity = entry.get("entity") if "entity" in entry else entry
                if isinstance(entity, dict):
                    node_list.append(entity)

    entity_obj = payload.get("entity")
    if isinstance(entity_obj, dict):
        node_list.append(entity_obj)

    nodes_by_id: dict[str, MetadataAsset] = {root_asset.provider_asset_id: root_asset}
    for raw_node in node_list:
        node_id = str(raw_node.get("id") or "")
        if node_id and node_id not in nodes_by_id:
            nodes_by_id[node_id] = normalize_openmetadata_asset(raw_node, retrieved_at=ts)

    def _iter_edges(container: Any, default_dir: str) -> list[tuple[str, dict[str, Any]]]:
        if isinstance(container, dict):
            return [(default_dir, v) for v in container.values() if isinstance(v, dict)]
        if isinstance(container, list):
            return [(default_dir, v) for v in container if isinstance(v, dict)]
        return []

    edges: list[LineageEdge] = []
    raw_edges: list[tuple[str, dict[str, Any]]] = [
        *_iter_edges(payload.get("upstreamEdges"), "upstream"),
        *_iter_edges(payload.get("downstreamEdges"), "downstream"),
        *_iter_edges(payload.get("edges"), "upstream"),
    ]

    seen_edges: set[tuple[str, str]] = set()
    for default_dir, edge in raw_edges:
        from_entity = edge.get("fromEntity")
        to_entity = edge.get("toEntity")
        from_id = str(
            from_entity.get("id")
            if isinstance(from_entity, dict)
            else from_entity or edge.get("fromId") or ""
        )
        to_id = str(
            to_entity.get("id")
            if isinstance(to_entity, dict)
            else to_entity or edge.get("toId") or ""
        )
        if not from_id or not to_id or (from_id, to_id) in seen_edges:
            continue
        seen_edges.add((from_id, to_id))

        src_node = nodes_by_id.get(from_id)
        tgt_node = nodes_by_id.get(to_id)
        src_qn = (
            src_node.qualified_name
            if src_node
            else normalize_qualified_name(
                str(
                    from_entity.get("fullyQualifiedName")
                    if isinstance(from_entity, dict)
                    else from_id
                )
            )
        )
        tgt_qn = (
            tgt_node.qualified_name
            if tgt_node
            else normalize_qualified_name(
                str(to_entity.get("fullyQualifiedName") if isinstance(to_entity, dict) else to_id)
            )
        )

        direction = (
            "downstream"
            if from_id == root_asset.provider_asset_id
            else ("upstream" if to_id == root_asset.provider_asset_id else default_dir)
        )

        col_maps: list[ColumnLineageMapping] = []
        lineage_details = edge.get("lineageDetails") or {}
        raw_col_maps = edge.get("columns") or lineage_details.get("columnsLineage") or []
        for cm in raw_col_maps:
            from_cols = [normalize_qualified_name(str(c)) for c in cm.get("fromColumns") or []]
            to_col = str(cm.get("toColumn") or "")
            if to_col:
                col_maps.append(
                    ColumnLineageMapping(
                        source_columns=from_cols,
                        target_column=to_col.split(".")[-1],
                        transformation=cm.get("function"),
                    )
                )

        edges.append(
            LineageEdge(
                source_asset_id=f"openmetadata:{from_id}",
                source_qualified_name=src_qn,
                target_asset_id=f"openmetadata:{to_id}",
                target_qualified_name=tgt_qn,
                direction=direction,
                column_mappings=col_maps,
                provider="openmetadata",
                retrieved_at=ts,
                raw=edge,
            )
        )

    return LineageGraph(
        root_asset_id=root_asset.id,
        root_qualified_name=root_asset.qualified_name,
        nodes=list(nodes_by_id.values()),
        edges=edges,
        provider="openmetadata",
        retrieved_at=ts,
    )


def normalize_datahub_lineage(
    root_asset: MetadataAsset,
    upstream_payload: dict[str, Any],
    downstream_payload: dict[str, Any] | None = None,
    retrieved_at: datetime | None = None,
) -> LineageGraph:
    """Normalize DataHub GraphQL searchAcrossLineage responses into LineageGraph."""
    ts = retrieved_at or datetime.now(UTC)
    nodes_by_urn: dict[str, MetadataAsset] = {root_asset.provider_asset_id: root_asset}
    edges: list[LineageEdge] = []

    def _collect(payload: dict[str, Any] | None, direction: str) -> None:
        if not payload:
            return
        results = (payload.get("searchAcrossLineage") or {}).get("searchResults") or []
        for item in results:
            entity = item.get("entity") or {}
            urn = str(entity.get("urn") or "")
            if not urn:
                continue
            if urn not in nodes_by_urn:
                nodes_by_urn[urn] = normalize_datahub_asset(entity, retrieved_at=ts)
            node = nodes_by_urn[urn]
            if direction == "upstream":
                src_id, src_qn = node.id, node.qualified_name
                tgt_id, tgt_qn = root_asset.id, root_asset.qualified_name
            else:
                src_id, src_qn = root_asset.id, root_asset.qualified_name
                tgt_id, tgt_qn = node.id, node.qualified_name

            edges.append(
                LineageEdge(
                    source_asset_id=src_id,
                    source_qualified_name=src_qn,
                    target_asset_id=tgt_id,
                    target_qualified_name=tgt_qn,
                    direction="upstream" if direction == "upstream" else "downstream",
                    column_mappings=[],
                    provider="datahub",
                    retrieved_at=ts,
                    raw=item,
                )
            )

    _collect(upstream_payload, "upstream")
    _collect(downstream_payload, "downstream")

    return LineageGraph(
        root_asset_id=root_asset.id,
        root_qualified_name=root_asset.qualified_name,
        nodes=list(nodes_by_urn.values()),
        edges=edges,
        provider="datahub",
        retrieved_at=ts,
    )
