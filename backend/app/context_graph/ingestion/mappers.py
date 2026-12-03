"""Mappers turning Phase 1 ScanResult and Phase 2/3 Metadata models into CECG drafts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import sqlglot
from sqlglot import exp

from app.context_graph.ingestion.canonical import make_canonical_key
from app.database.connection.models import DataSource
from app.database.discovery.scanner import ScanResult
from app.metadata.base.models import GlossaryTerm, LineageGraph, MetadataAsset
from app.metadata.normalization.asset_normalizer import normalize_qualified_name


@dataclass(slots=True)
class EntityDraft:
    """Normalized entity waiting to be upserted into cg_entities."""

    canonical_key: str
    type: str
    name: str
    qualified_name: str
    description: str | None
    attributes: dict[str, Any]
    provider: str
    provider_asset_id: str
    retrieval_path: Literal["mcp", "native"]
    retrieved_at: datetime
    evidence: dict[str, Any]
    raw_payload: dict[str, Any]
    scoped_to_sync: bool = True


@dataclass(slots=True)
class RelationshipDraft:
    """Normalized relationship waiting to be upserted into cg_relationships."""

    source_key: str
    target_key: str
    type: str
    attributes: dict[str, Any]
    inferred: bool
    confidence: float
    provider: str
    provider_asset_id: str
    retrieval_path: Literal["mcp", "native"]
    retrieved_at: datetime
    evidence: dict[str, Any]
    raw_payload: dict[str, Any]


@dataclass(slots=True)
class GraphBatch:
    """Collected entities and relationships from a single sync unit."""

    entities: list[EntityDraft] = field(default_factory=list)
    relationships: list[RelationshipDraft] = field(default_factory=list)


def _add_entity(registry: dict[str, EntityDraft], draft: EntityDraft) -> None:
    existing = registry.get(draft.canonical_key)
    if existing is None:
        registry[draft.canonical_key] = draft
        return
    if not existing.description and draft.description:
        existing.description = draft.description
    for key, val in draft.attributes.items():
        if key not in existing.attributes and val is not None:
            existing.attributes[key] = val
    existing.scoped_to_sync = existing.scoped_to_sync or draft.scoped_to_sync


def _extract_sql_dependencies(sql_text: str, dialect: str, default_schema: str) -> list[str]:
    """Extract referenced `<schema>.<table>` qualified names from a SQL view definition."""
    if not sql_text.strip():
        return []
    read_dialect = "mysql" if dialect == "mysql" else "postgres"
    try:
        parsed = sqlglot.parse_one(sql_text, read=read_dialect)
    except Exception:
        return []
    refs: list[str] = []
    for tbl in parsed.find_all(exp.Table):
        tname = (tbl.name or "").strip().lower()
        if not tname:
            continue
        sname = (tbl.db or default_schema).strip().lower()
        fqn = f"{sname}.{tname}"
        if fqn not in refs:
            refs.append(fqn)
    return refs


def map_scan_result_to_graph(
    scan: ScanResult,
    data_source: DataSource,
    provider_name: str | None = None,
) -> GraphBatch:
    """Map a Phase 1 database ScanResult into canonical CECG entities and relationships."""
    provider = provider_name or f"{scan.dialect}_adapter"
    ts = scan.scanned_at if scan.scanned_at.tzinfo else scan.scanned_at.replace(tzinfo=UTC)
    entities: dict[str, EntityDraft] = {}
    relationships: list[RelationshipDraft] = []

    db_name = data_source.database.strip()
    db_qn = db_name.lower()
    db_key = make_canonical_key("database", db_qn)
    _add_entity(
        entities,
        EntityDraft(
            canonical_key=db_key,
            type="database",
            name=db_name,
            qualified_name=db_qn,
            description=None,
            attributes={"dialect": scan.dialect, "data_source_id": str(data_source.id)},
            provider=provider,
            provider_asset_id=f"{data_source.id}:database:{db_qn}",
            retrieval_path="native",
            retrieved_at=ts,
            evidence={"source": "database_scan", "data_source_name": data_source.name},
            raw_payload={"database": db_name, "dialect": scan.dialect},
            scoped_to_sync=False,
        ),
    )

    for schema in scan.schemas:
        schema_qn = schema.name.strip().lower()
        schema_key = make_canonical_key("schema", schema_qn)
        _add_entity(
            entities,
            EntityDraft(
                canonical_key=schema_key,
                type="schema",
                name=schema.name,
                qualified_name=schema_qn,
                description=schema.description,
                attributes={"owner": schema.owner, "data_sources": [str(data_source.id)]},
                provider=provider,
                provider_asset_id=f"{data_source.id}:schema:{schema_qn}",
                retrieval_path="native",
                retrieved_at=ts,
                evidence={"source": "database_scan", "data_source_name": data_source.name},
                raw_payload=schema.model_dump(mode="json"),
                scoped_to_sync=False,
            ),
        )
        relationships.append(
            RelationshipDraft(
                source_key=db_key,
                target_key=schema_key,
                type="CONTAINS",
                attributes={"data_source_id": str(data_source.id)},
                inferred=False,
                confidence=1.0,
                provider=provider,
                provider_asset_id=f"{data_source.id}:contains:{db_qn}->{schema_qn}",
                retrieval_path="native",
                retrieved_at=ts,
                evidence={"source": "database_scan"},
                raw_payload={"parent": db_qn, "child": schema_qn},
            )
        )

    for table in scan.tables:
        table_qn = f"{table.schema_name}.{table.table_name}".lower()
        table_key = make_canonical_key("dataset", table_qn)
        schema_qn = table.schema_name.strip().lower()
        schema_key = make_canonical_key("schema", schema_qn)
        table_payload = {
            "schema_name": table.schema_name,
            "table_name": table.table_name,
            "kind": table.kind,
            "description": table.description,
            "row_estimate": table.row_estimate,
            "primary_keys": table.primary_keys,
            "column_count": len(table.columns),
        }
        _add_entity(
            entities,
            EntityDraft(
                canonical_key=table_key,
                type="dataset",
                name=table.table_name,
                qualified_name=table_qn,
                description=table.description,
                attributes={
                    "kind": table.kind,
                    "row_estimate": table.row_estimate,
                    "primary_keys": table.primary_keys,
                    "dialects": [scan.dialect],
                    "data_sources": [str(data_source.id)],
                },
                provider=provider,
                provider_asset_id=f"{data_source.id}:{table_qn}",
                retrieval_path="native",
                retrieved_at=ts,
                evidence={
                    "source": "database_scan",
                    "dialect": scan.dialect,
                    "data_source_name": data_source.name,
                },
                raw_payload=table_payload,
                scoped_to_sync=True,
            ),
        )
        relationships.append(
            RelationshipDraft(
                source_key=schema_key,
                target_key=table_key,
                type="CONTAINS",
                attributes={},
                inferred=False,
                confidence=1.0,
                provider=provider,
                provider_asset_id=f"{data_source.id}:contains:{schema_qn}->{table_qn}",
                retrieval_path="native",
                retrieved_at=ts,
                evidence={"source": "database_scan"},
                raw_payload={"schema": schema_qn, "dataset": table_qn},
            )
        )
        relationships.append(
            RelationshipDraft(
                source_key=table_key,
                target_key=db_key,
                type="STORED_IN",
                attributes={"dialect": scan.dialect},
                inferred=False,
                confidence=1.0,
                provider=provider,
                provider_asset_id=f"{data_source.id}:stored_in:{table_qn}->{db_qn}",
                retrieval_path="native",
                retrieved_at=ts,
                evidence={"source": "database_scan"},
                raw_payload={"dataset": table_qn, "database": db_qn},
            )
        )

        for col in table.columns:
            col_qn = f"{table_qn}.{col.name}".lower()
            col_key = make_canonical_key("column", col_qn)
            _add_entity(
                entities,
                EntityDraft(
                    canonical_key=col_key,
                    type="column",
                    name=col.name,
                    qualified_name=col_qn,
                    description=col.description,
                    attributes={
                        "data_type": col.data_type,
                        "normalized_type": col.normalized_type,
                        "nullable": col.nullable,
                        "is_pk": col.is_pk,
                        "ordinal": col.ordinal,
                        "data_sources": [str(data_source.id)],
                    },
                    provider=provider,
                    provider_asset_id=f"{data_source.id}:{col_qn}",
                    retrieval_path="native",
                    retrieved_at=ts,
                    evidence={"source": "database_scan", "dialect": scan.dialect},
                    raw_payload=col.model_dump(mode="json"),
                    scoped_to_sync=True,
                ),
            )
            relationships.append(
                RelationshipDraft(
                    source_key=table_key,
                    target_key=col_key,
                    type="CONTAINS",
                    attributes={"ordinal": col.ordinal},
                    inferred=False,
                    confidence=1.0,
                    provider=provider,
                    provider_asset_id=f"{data_source.id}:contains:{table_qn}->{col_qn}",
                    retrieval_path="native",
                    retrieved_at=ts,
                    evidence={"source": "database_scan"},
                    raw_payload={"dataset": table_qn, "column": col_qn},
                )
            )

    for fk in scan.relationships:
        src_table_qn = f"{fk.source_schema}.{fk.source_table}".lower()
        tgt_table_qn = f"{fk.target_schema}.{fk.target_table}".lower()
        src_table_key = make_canonical_key("dataset", src_table_qn)
        tgt_table_key = make_canonical_key("dataset", tgt_table_qn)
        if src_table_key in entities and tgt_table_key in entities:
            relationships.append(
                RelationshipDraft(
                    source_key=src_table_key,
                    target_key=tgt_table_key,
                    type="REFERENCES",
                    attributes={
                        "constraint_name": fk.constraint_name,
                        "column_pairs": [f"{fk.source_column}->{fk.target_column}"],
                    },
                    inferred=fk.inferred,
                    confidence=fk.confidence,
                    provider=provider,
                    provider_asset_id=(
                        f"{data_source.id}:fk:{src_table_qn}.{fk.source_column}->{tgt_table_qn}.{fk.target_column}"
                    ),
                    retrieval_path="native",
                    retrieved_at=ts,
                    evidence={"source": "foreign_key", "constraint_name": fk.constraint_name},
                    raw_payload=fk.model_dump(mode="json"),
                )
            )
        src_col_key = make_canonical_key("column", f"{src_table_qn}.{fk.source_column}")
        tgt_col_key = make_canonical_key("column", f"{tgt_table_qn}.{fk.target_column}")
        if src_col_key in entities and tgt_col_key in entities:
            relationships.append(
                RelationshipDraft(
                    source_key=src_col_key,
                    target_key=tgt_col_key,
                    type="REFERENCES",
                    attributes={"constraint_name": fk.constraint_name},
                    inferred=fk.inferred,
                    confidence=fk.confidence,
                    provider=provider,
                    provider_asset_id=f"{data_source.id}:col_fk:{src_col_key}->{tgt_col_key}",
                    retrieval_path="native",
                    retrieved_at=ts,
                    evidence={"source": "foreign_key", "constraint_name": fk.constraint_name},
                    raw_payload=fk.model_dump(mode="json"),
                )
            )

    for view in scan.views:
        view_qn = f"{view.schema_name}.{view.name}".lower()
        view_key = make_canonical_key("dataset", view_qn)
        if view_key not in entities:
            continue
        entities[view_key].attributes["view_definition"] = view.definition
        deps = _extract_sql_dependencies(view.definition, scan.dialect, view.schema_name)
        for dep_qn in deps:
            if dep_qn == view_qn:
                continue
            dep_key = make_canonical_key("dataset", dep_qn)
            if dep_key not in entities:
                continue
            relationships.append(
                RelationshipDraft(
                    source_key=view_key,
                    target_key=dep_key,
                    type="DERIVED_FROM",
                    attributes={"derived_via": "sqlglot_view_parse"},
                    inferred=True,
                    confidence=0.9,
                    provider=provider,
                    provider_asset_id=f"{data_source.id}:view_dep:{view_qn}->{dep_qn}",
                    retrieval_path="native",
                    retrieved_at=ts,
                    evidence={"source": "sqlglot_view_parse", "view": view_qn},
                    raw_payload={"view": view_qn, "referenced_table": dep_qn},
                )
            )

    return GraphBatch(entities=list(entities.values()), relationships=relationships)


def _asset_entity_type(raw_type: str) -> str:
    lowered = raw_type.strip().lower()
    if lowered == "dashboard":
        return "dashboard"
    if lowered in ("business_metric", "metric"):
        return "business_metric"
    return "dataset"


def map_metadata_assets_to_graph(
    assets: list[MetadataAsset],
    lineage_graphs: list[LineageGraph],
    glossary_terms: list[GlossaryTerm],
    provider_name: str,
) -> GraphBatch:
    """Map normalized metadata assets, owners, tags, glossary terms, and lineage to CECG."""
    entities: dict[str, EntityDraft] = {}
    relationships: list[RelationshipDraft] = []
    seen_rel_keys: set[tuple[str, str, str]] = set()

    def _add_rel(rel: RelationshipDraft) -> None:
        key = (rel.source_key, rel.target_key, rel.type)
        if key in seen_rel_keys:
            return
        seen_rel_keys.add(key)
        relationships.append(rel)

    def _ingest_asset(asset: MetadataAsset) -> str:
        etype = _asset_entity_type(asset.type)
        norm_qn = normalize_qualified_name(asset.qualified_name)
        asset_key = make_canonical_key(etype, norm_qn)
        retrieval: Literal["mcp", "native"] = asset.retrieval_path or "native"
        ts = (
            asset.retrieved_at
            if asset.retrieved_at.tzinfo
            else asset.retrieved_at.replace(tzinfo=UTC)
        )

        _add_entity(
            entities,
            EntityDraft(
                canonical_key=asset_key,
                type=etype,
                name=asset.name,
                qualified_name=norm_qn,
                description=asset.description,
                attributes={
                    "kind": asset.type,
                    "tags": list(asset.tags),
                    "domain": asset.domain,
                },
                provider=asset.provider or provider_name,
                provider_asset_id=asset.provider_asset_id,
                retrieval_path=retrieval,
                retrieved_at=ts,
                evidence={"source": "metadata_catalog", "raw_fqn": asset.qualified_name},
                raw_payload=asset.raw or asset.model_dump(mode="json"),
                scoped_to_sync=True,
            ),
        )

        for field_item in asset.schema_fields:
            col_qn = f"{norm_qn}.{field_item.name.strip().lower()}"
            col_key = make_canonical_key("column", col_qn)
            _add_entity(
                entities,
                EntityDraft(
                    canonical_key=col_key,
                    type="column",
                    name=field_item.name,
                    qualified_name=col_qn,
                    description=field_item.description,
                    attributes={
                        "data_type": field_item.data_type,
                        "normalized_type": field_item.normalized_type,
                        "nullable": field_item.nullable,
                        "ordinal": field_item.ordinal,
                        "tags": list(field_item.tags),
                    },
                    provider=asset.provider or provider_name,
                    provider_asset_id=f"{asset.provider_asset_id}:{field_item.name}",
                    retrieval_path=retrieval,
                    retrieved_at=ts,
                    evidence={"source": "metadata_catalog_column"},
                    raw_payload=field_item.model_dump(mode="json"),
                    scoped_to_sync=True,
                ),
            )
            _add_rel(
                RelationshipDraft(
                    source_key=asset_key,
                    target_key=col_key,
                    type="CONTAINS",
                    attributes={"ordinal": field_item.ordinal},
                    inferred=False,
                    confidence=1.0,
                    provider=asset.provider or provider_name,
                    provider_asset_id=f"{asset.provider_asset_id}:contains:{col_qn}",
                    retrieval_path=retrieval,
                    retrieved_at=ts,
                    evidence={"source": "metadata_catalog"},
                    raw_payload={"asset": norm_qn, "column": col_qn},
                )
            )
            for tag in field_item.tags:
                policy_qn = tag.strip().lower()
                policy_key = make_canonical_key("policy", policy_qn)
                _add_entity(
                    entities,
                    EntityDraft(
                        canonical_key=policy_key,
                        type="policy",
                        name=tag,
                        qualified_name=policy_qn,
                        description=None,
                        attributes={"tag": tag},
                        provider=asset.provider or provider_name,
                        provider_asset_id=tag,
                        retrieval_path=retrieval,
                        retrieved_at=ts,
                        evidence={"source": "catalog_tag"},
                        raw_payload={"tag": tag},
                        scoped_to_sync=False,
                    ),
                )
                _add_rel(
                    RelationshipDraft(
                        source_key=col_key,
                        target_key=policy_key,
                        type="TAGGED_WITH",
                        attributes={},
                        inferred=False,
                        confidence=1.0,
                        provider=asset.provider or provider_name,
                        provider_asset_id=f"{col_qn}:tag:{tag}",
                        retrieval_path=retrieval,
                        retrieved_at=ts,
                        evidence={"source": "catalog_tag"},
                        raw_payload={"column": col_qn, "tag": tag},
                    )
                )

        for tag in asset.tags:
            policy_qn = tag.strip().lower()
            policy_key = make_canonical_key("policy", policy_qn)
            _add_entity(
                entities,
                EntityDraft(
                    canonical_key=policy_key,
                    type="policy",
                    name=tag,
                    qualified_name=policy_qn,
                    description=None,
                    attributes={"tag": tag},
                    provider=asset.provider or provider_name,
                    provider_asset_id=tag,
                    retrieval_path=retrieval,
                    retrieved_at=ts,
                    evidence={"source": "catalog_tag"},
                    raw_payload={"tag": tag},
                    scoped_to_sync=False,
                ),
            )
            _add_rel(
                RelationshipDraft(
                    source_key=asset_key,
                    target_key=policy_key,
                    type="TAGGED_WITH",
                    attributes={},
                    inferred=False,
                    confidence=1.0,
                    provider=asset.provider or provider_name,
                    provider_asset_id=f"{asset.provider_asset_id}:tag:{tag}",
                    retrieval_path=retrieval,
                    retrieved_at=ts,
                    evidence={"source": "catalog_tag"},
                    raw_payload={"asset": norm_qn, "tag": tag},
                )
            )

        if asset.domain:
            dom_qn = asset.domain.strip().lower()
            dom_key = make_canonical_key("domain", dom_qn)
            _add_entity(
                entities,
                EntityDraft(
                    canonical_key=dom_key,
                    type="domain",
                    name=asset.domain,
                    qualified_name=dom_qn,
                    description=None,
                    attributes={},
                    provider=asset.provider or provider_name,
                    provider_asset_id=asset.domain,
                    retrieval_path=retrieval,
                    retrieved_at=ts,
                    evidence={"source": "catalog_domain"},
                    raw_payload={"domain": asset.domain},
                    scoped_to_sync=False,
                ),
            )
            _add_rel(
                RelationshipDraft(
                    source_key=asset_key,
                    target_key=dom_key,
                    type="RELATES_TO",
                    attributes={"relation": "belongs_to_domain"},
                    inferred=False,
                    confidence=1.0,
                    provider=asset.provider or provider_name,
                    provider_asset_id=f"{asset.provider_asset_id}:domain:{dom_qn}",
                    retrieval_path=retrieval,
                    retrieved_at=ts,
                    evidence={"source": "catalog_domain"},
                    raw_payload={"asset": norm_qn, "domain": asset.domain},
                )
            )

        for owner in asset.owners:
            owner_qn = owner.name.strip().lower()
            owner_key = make_canonical_key("owner", owner_qn)
            _add_entity(
                entities,
                EntityDraft(
                    canonical_key=owner_key,
                    type="owner",
                    name=owner.display_name or owner.name,
                    qualified_name=owner_qn,
                    description=None,
                    attributes={
                        "owner_type": owner.type,
                        "display_name": owner.display_name,
                        "email": owner.email,
                    },
                    provider=asset.provider or provider_name,
                    provider_asset_id=owner.id or owner.name,
                    retrieval_path=retrieval,
                    retrieved_at=ts,
                    evidence={"source": "catalog_owner"},
                    raw_payload=owner.model_dump(mode="json"),
                    scoped_to_sync=False,
                ),
            )
            _add_rel(
                RelationshipDraft(
                    source_key=asset_key,
                    target_key=owner_key,
                    type="OWNED_BY",
                    attributes={"owner_type": owner.type},
                    inferred=False,
                    confidence=1.0,
                    provider=asset.provider or provider_name,
                    provider_asset_id=f"{asset.provider_asset_id}:owner:{owner_qn}",
                    retrieval_path=retrieval,
                    retrieved_at=ts,
                    evidence={"source": "catalog_owner"},
                    raw_payload={"asset": norm_qn, "owner": owner.model_dump(mode="json")},
                )
            )

        for term in asset.glossary_terms:
            term_key = _ingest_glossary_term(entities, term, retrieval)
            _add_rel(
                RelationshipDraft(
                    source_key=asset_key,
                    target_key=term_key,
                    type="DEFINED_BY",
                    attributes={},
                    inferred=False,
                    confidence=1.0,
                    provider=term.provider or provider_name,
                    provider_asset_id=f"{asset.provider_asset_id}:term:{term.provider_asset_id}",
                    retrieval_path=retrieval,
                    retrieved_at=ts,
                    evidence={"source": "catalog_glossary"},
                    raw_payload={"asset": norm_qn, "term": term.name},
                )
            )

        return asset_key

    for asset in assets:
        _ingest_asset(asset)

    for term in glossary_terms:
        _ingest_glossary_term(entities, term, "native")

    for graph in lineage_graphs:
        graph_path: Literal["mcp", "native"] = graph.retrieval_path or "native"
        for node in graph.nodes:
            _ingest_asset(node)
        for edge in graph.edges:
            # Provider LineageEdge runs data-flow source -> target (upstream -> downstream).
            # CECG DERIVED_FROM runs dependent (target) -> upstream (source).
            upstream_qn = normalize_qualified_name(edge.source_qualified_name)
            downstream_qn = normalize_qualified_name(edge.target_qualified_name)
            if not upstream_qn or not downstream_qn or upstream_qn == downstream_qn:
                continue
            upstream_key = make_canonical_key("dataset", upstream_qn)
            downstream_key = make_canonical_key("dataset", downstream_qn)
            ts = (
                edge.retrieved_at
                if edge.retrieved_at.tzinfo
                else edge.retrieved_at.replace(tzinfo=UTC)
            )
            for placeholder_key, placeholder_qn, aid in (
                (upstream_key, upstream_qn, edge.source_asset_id),
                (downstream_key, downstream_qn, edge.target_asset_id),
            ):
                if placeholder_key not in entities:
                    _add_entity(
                        entities,
                        EntityDraft(
                            canonical_key=placeholder_key,
                            type="dataset",
                            name=placeholder_qn.split(".")[-1],
                            qualified_name=placeholder_qn,
                            description=None,
                            attributes={"placeholder": True},
                            provider=edge.provider or provider_name,
                            provider_asset_id=aid,
                            retrieval_path=graph_path,
                            retrieved_at=ts,
                            evidence={"source": "lineage_endpoint"},
                            raw_payload={"qualified_name": placeholder_qn},
                            scoped_to_sync=False,
                        ),
                    )
            _add_rel(
                RelationshipDraft(
                    source_key=downstream_key,
                    target_key=upstream_key,
                    type="DERIVED_FROM",
                    attributes={
                        "column_mappings": [
                            m.model_dump(mode="json") for m in edge.column_mappings
                        ],
                    },
                    inferred=False,
                    confidence=1.0,
                    provider=edge.provider or provider_name,
                    provider_asset_id=f"{edge.source_asset_id}->{edge.target_asset_id}",
                    retrieval_path=graph_path,
                    retrieved_at=ts,
                    evidence={"source": "metadata_lineage", "direction": edge.direction},
                    raw_payload=edge.raw or edge.model_dump(mode="json"),
                )
            )

    return GraphBatch(entities=list(entities.values()), relationships=relationships)


def _ingest_glossary_term(
    entities: dict[str, EntityDraft],
    term: GlossaryTerm,
    retrieval_path: Literal["mcp", "native"],
) -> str:
    raw_qn = term.fully_qualified_name or (
        f"{term.glossary_name}.{term.name}" if term.glossary_name else term.name
    )
    term_qn = " ".join(raw_qn.strip().lower().split())
    term_key = make_canonical_key("glossary_term", term_qn)
    ts = term.retrieved_at if term.retrieved_at.tzinfo else term.retrieved_at.replace(tzinfo=UTC)
    _add_entity(
        entities,
        EntityDraft(
            canonical_key=term_key,
            type="glossary_term",
            name=term.name,
            qualified_name=term_qn,
            description=term.description,
            attributes={
                "glossary_name": term.glossary_name,
                "synonyms": list(term.synonyms),
            },
            provider=term.provider,
            provider_asset_id=term.provider_asset_id,
            retrieval_path=retrieval_path,
            retrieved_at=ts,
            evidence={"source": "catalog_glossary"},
            raw_payload=term.raw or term.model_dump(mode="json"),
            scoped_to_sync=False,
        ),
    )
    return term_key
