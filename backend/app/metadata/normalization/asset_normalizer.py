"""Normalization helpers for metadata assets, owners, schemas, glossary terms, and quality."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from app.database.base.types import normalize_vendor_type
from app.metadata.base.models import (
    GlossaryTerm,
    MetadataAsset,
    Owner,
    QualityStatus,
    SchemaField,
)

_DATAHUB_URN_RE = re.compile(r"^urn:li:dataset:\([^,]+,([^,]+),[^)]+\)$")


def normalize_qualified_name(raw_name: str) -> str:
    """Normalize provider-specific FQN/URN into canonical `<schema>.<table>` lowercase form.

    Examples:
        - OpenMetadata `demo_pg.demo_ecommerce.core.customers` -> `core.customers`
        - DataHub `urn:li:dataset:(urn:li:dataPlatform:postgres,demo_ecommerce.core.customers,PROD)`
          -> `core.customers`
        - LocalRegistry `core.customers` -> `core.customers`
    """
    cleaned = raw_name.strip()
    match = _DATAHUB_URN_RE.match(cleaned)
    if match:
        cleaned = match.group(1).strip()

    parts = [p.strip().lower() for p in cleaned.split(".") if p.strip()]
    if len(parts) >= 2:
        return f"{parts[-2]}.{parts[-1]}"
    return cleaned.lower()


def _extract_om_tags(raw_tags: list[dict[str, Any]] | None) -> list[str]:
    tags: list[str] = []
    for item in raw_tags or []:
        tag_fqn = item.get("tagFQN") or item.get("name")
        if tag_fqn:
            tags.append(str(tag_fqn))
    return tags


def _extract_om_owners(raw_owners: list[dict[str, Any]] | None) -> list[Owner]:
    owners: list[Owner] = []
    for item in raw_owners or []:
        name = item.get("name") or item.get("displayName") or ""
        if not name:
            continue
        raw_type = str(item.get("type") or "team").lower()
        owner_type = "user" if raw_type == "user" else "team"
        owners.append(
            Owner(
                id=str(item["id"]) if item.get("id") else None,
                name=str(name),
                display_name=item.get("displayName"),
                type=owner_type,
            )
        )
    return owners


def normalize_openmetadata_glossary_term(
    payload: dict[str, Any],
    retrieved_at: datetime | None = None,
) -> GlossaryTerm:
    """Normalize an OpenMetadata glossaryTerm or tag-backed glossary term payload."""
    ts = retrieved_at or datetime.now(UTC)
    fqn = str(
        payload.get("fullyQualifiedName") or payload.get("tagFQN") or payload.get("name") or ""
    )
    glossary_ref = payload.get("glossary") or {}
    glossary_name = (
        glossary_ref.get("name")
        if isinstance(glossary_ref, dict)
        else (fqn.split(".", 1)[0] if "." in fqn else None)
    )
    name = str(payload.get("displayName") or payload.get("name") or fqn.split(".")[-1])
    provider_id = str(payload.get("id") or fqn)
    return GlossaryTerm(
        id=str(payload["id"]) if payload.get("id") else None,
        name=name,
        fully_qualified_name=fqn or None,
        glossary_name=glossary_name,
        description=payload.get("description"),
        synonyms=[str(s) for s in payload.get("synonyms", [])],
        provider="openmetadata",
        provider_asset_id=provider_id,
        retrieved_at=ts,
        raw=payload,
    )


def normalize_openmetadata_asset(
    payload: dict[str, Any],
    asset_type: str = "table",
    retrieved_at: datetime | None = None,
) -> MetadataAsset:
    """Normalize an OpenMetadata table/entity JSON payload into MetadataAsset."""
    ts = retrieved_at or datetime.now(UTC)
    raw_fqn = str(payload.get("fullyQualifiedName") or payload.get("name") or "")
    table_type_raw = str(payload.get("tableType") or asset_type).lower()
    if "view" in table_type_raw and "materialized" in table_type_raw:
        norm_type = "materialized_view"
    elif "view" in table_type_raw:
        norm_type = "view"
    else:
        norm_type = "table" if asset_type == "table" else asset_type

    all_tags = payload.get("tags") or []
    tags: list[str] = []
    glossary_terms: list[GlossaryTerm] = []
    for tag in all_tags:
        source = str(tag.get("source") or "").lower()
        tag_fqn = str(tag.get("tagFQN") or tag.get("name") or "")
        if source == "glossary":
            glossary_terms.append(normalize_openmetadata_glossary_term(tag, retrieved_at=ts))
        elif tag_fqn:
            tags.append(tag_fqn)

    columns = payload.get("columns") or []
    schema_fields: list[SchemaField] = []
    for idx, col in enumerate(columns, start=1):
        raw_dtype = str(col.get("dataTypeDisplay") or col.get("dataType") or "other")
        col_tags = _extract_om_tags(col.get("tags"))
        # Also collect column-level glossary tags into asset glossary_terms or keep tags on field
        constraint = str(col.get("constraint") or "").upper()
        schema_fields.append(
            SchemaField(
                name=str(col.get("name") or ""),
                data_type=raw_dtype,
                normalized_type=normalize_vendor_type("postgres", raw_dtype),
                nullable=(constraint != "NOT_NULL" and constraint != "PRIMARY_KEY"),
                description=col.get("description"),
                tags=col_tags,
                ordinal=int(col.get("ordinalPosition") or idx),
            )
        )

    owners = _extract_om_owners(payload.get("owners"))
    domain_obj = payload.get("domain") or (payload.get("domains") or [None])[0]
    domain_name = domain_obj.get("name") if isinstance(domain_obj, dict) else None
    provider_id = str(payload.get("id") or raw_fqn)

    return MetadataAsset(
        id=f"openmetadata:{provider_id}",
        provider="openmetadata",
        provider_asset_id=provider_id,
        type=norm_type,
        name=str(payload.get("name") or raw_fqn.split(".")[-1]),
        qualified_name=normalize_qualified_name(raw_fqn),
        description=payload.get("description"),
        tags=tags,
        domain=domain_name,
        owners=owners,
        glossary_terms=glossary_terms,
        schema_fields=schema_fields,
        retrieved_at=ts,
        raw=payload,
    )


def normalize_datahub_glossary_term(
    payload: dict[str, Any],
    retrieved_at: datetime | None = None,
) -> GlossaryTerm:
    """Normalize a DataHub GraphQL GlossaryTerm entity payload."""
    ts = retrieved_at or datetime.now(UTC)
    urn = str(payload.get("urn") or "")
    props = payload.get("properties") or {}
    parent_nodes = (payload.get("parentNodes") or {}).get("nodes") or []
    glossary_name = None
    if parent_nodes:
        glossary_name = (parent_nodes[0].get("properties") or {}).get("name") or parent_nodes[
            0
        ].get("name")
    name = str(props.get("name") or payload.get("name") or urn.split(":")[-1])
    return GlossaryTerm(
        id=urn or None,
        name=name,
        fully_qualified_name=urn or name,
        glossary_name=glossary_name,
        description=props.get("description") or payload.get("description"),
        synonyms=[],
        provider="datahub",
        provider_asset_id=urn or name,
        retrieved_at=ts,
        raw=payload,
    )


def normalize_datahub_asset(
    payload: dict[str, Any],
    retrieved_at: datetime | None = None,
) -> MetadataAsset:
    """Normalize a DataHub GraphQL Dataset payload into MetadataAsset."""
    ts = retrieved_at or datetime.now(UTC)
    urn = str(payload.get("urn") or "")
    props = payload.get("properties") or {}
    editable_props = payload.get("editableProperties") or {}
    raw_name = str(props.get("name") or payload.get("name") or urn)
    qualified = normalize_qualified_name(urn if urn.startswith("urn:li:dataset:") else raw_name)
    short_name = qualified.split(".")[-1]

    sub_types = (payload.get("subTypes") or {}).get("typeNames") or []
    norm_type = "view" if any("view" in str(st).lower() for st in sub_types) else "table"

    tags: list[str] = []
    for tag_assoc in (payload.get("tags") or {}).get("tags") or []:
        tag_obj = tag_assoc.get("tag") or {}
        t_name = (tag_obj.get("properties") or {}).get("name") or tag_obj.get("name")
        if t_name:
            tags.append(str(t_name))

    glossary_terms: list[GlossaryTerm] = []
    for term_assoc in (payload.get("glossaryTerms") or {}).get("terms") or []:
        term_obj = term_assoc.get("term") or {}
        if term_obj:
            glossary_terms.append(normalize_datahub_glossary_term(term_obj, retrieved_at=ts))

    owners: list[Owner] = []
    for owner_assoc in (payload.get("ownership") or {}).get("owners") or []:
        owner_obj = owner_assoc.get("owner") or {}
        o_urn = str(owner_obj.get("urn") or "")
        o_props = owner_obj.get("properties") or {}
        o_name = o_props.get("displayName") or owner_obj.get("username") or o_urn.split(":")[-1]
        if o_name:
            owner_type = "user" if "corpuser" in o_urn else "team"
            owners.append(
                Owner(
                    id=o_urn or None,
                    name=str(o_name),
                    display_name=o_props.get("displayName"),
                    type=owner_type,
                    email=o_props.get("email"),
                )
            )

    schema_meta = payload.get("schemaMetadata") or {}
    fields = schema_meta.get("fields") or []
    schema_fields: list[SchemaField] = []
    for idx, field in enumerate(fields, start=1):
        field_path = str(field.get("fieldPath") or "")
        native_type = str(field.get("nativeDataType") or field.get("type") or "other")
        field_tags: list[str] = []
        for ft in (field.get("globalTags") or {}).get("tags") or []:
            t_obj = ft.get("tag") or {}
            t_name = (t_obj.get("properties") or {}).get("name") or t_obj.get("name")
            if t_name:
                field_tags.append(str(t_name))
        schema_fields.append(
            SchemaField(
                name=field_path,
                data_type=native_type,
                normalized_type=normalize_vendor_type("postgres", native_type),
                nullable=bool(field.get("nullable", True)),
                description=field.get("description"),
                tags=field_tags,
                ordinal=idx,
            )
        )

    domain_obj = (payload.get("domain") or {}).get("domain") or {}
    domain_name = (domain_obj.get("properties") or {}).get("name")
    description = editable_props.get("description") or props.get("description")

    return MetadataAsset(
        id=f"datahub:{urn}",
        provider="datahub",
        provider_asset_id=urn,
        type=norm_type,
        name=short_name,
        qualified_name=qualified,
        description=description,
        tags=tags,
        domain=domain_name,
        owners=owners,
        glossary_terms=glossary_terms,
        schema_fields=schema_fields,
        retrieved_at=ts,
        raw=payload,
    )


def normalize_openmetadata_quality(
    asset_id: str,
    payload: dict[str, Any],
    retrieved_at: datetime | None = None,
) -> QualityStatus:
    """Normalize OpenMetadata test case results into QualityStatus."""
    ts = retrieved_at or datetime.now(UTC)
    cases = payload.get("data") or []
    total = len(cases)
    passed = 0
    failed = 0
    details: list[dict[str, Any]] = []
    last_run_at: datetime | None = None
    for case in cases:
        res = case.get("testCaseResult") or {}
        state = str(res.get("testCaseStatus") or "Unknown").lower()
        if state == "success":
            passed += 1
        elif state == "failed":
            failed += 1
        ts_ms = res.get("timestamp")
        if isinstance(ts_ms, (int, float)):
            dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC)
            if last_run_at is None or dt > last_run_at:
                last_run_at = dt
        details.append({"name": case.get("name"), "status": state})

    if total == 0:
        overall = "unknown"
    elif failed > 0:
        overall = "failing"
    elif passed == total:
        overall = "passing"
    else:
        overall = "warning"

    return QualityStatus(
        asset_id=asset_id,
        status=overall,
        total_tests=total,
        passed_tests=passed,
        failed_tests=failed,
        last_run_at=last_run_at,
        details=details,
        provider="openmetadata",
        retrieved_at=ts,
        raw=payload,
    )
