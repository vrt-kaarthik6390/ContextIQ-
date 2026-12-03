"""Import owners, glossary terms, and PII tags from Phase 2 metadata adapters safely."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph.ingestion.canonical import make_canonical_key
from app.context_graph.models import CGEntity
from app.governance.graph_sync import (
    sync_glossary_term_to_graph,
    sync_owner_to_graph,
    upsert_cg_node,
)
from app.governance.models import GovClassification, GovGlossaryTerm, GovOwner
from app.governance.pii import classify_column_pii
from app.governance.schemas import CatalogImportResponse
from app.metadata.base.adapter import MetadataAdapter
from app.metadata.normalization.asset_normalizer import normalize_qualified_name


def _norm(val: str) -> str:
    return " ".join(val.strip().lower().split())


def _tag_sensitivity(tags: list[str]) -> tuple[str, str | None] | None:
    joined = " ".join(tags).lower()
    if not joined:
        return None
    if "pii" in joined:
        return "pii", None
    if "confidential" in joined or "restricted" in joined:
        return "confidential", None
    if "internal" in joined:
        return "internal", None
    if "public" in joined:
        return "public", None
    return None


async def import_from_metadata_adapter(
    session: AsyncSession,
    adapter: MetadataAdapter,
) -> CatalogImportResponse:
    """Import glossary terms, owners, and PII tags without clobbering local edits."""
    provider = adapter.provider_name
    owners_imported = 0
    terms_imported = 0
    classifications_imported = 0
    conflicts_flagged = 0
    local_edits_preserved = 0

    owner_cache: dict[str, GovOwner] = {}
    existing_owners = (await session.scalars(select(GovOwner))).all()
    for o in existing_owners:
        owner_cache[o.normalized_name] = o

    async def _ensure_owner(
        name: str,
        display_name: str | None,
        owner_type: str,
        email: str | None,
    ) -> GovOwner:
        nonlocal owners_imported
        norm_name = _norm(name)
        existing = owner_cache.get(norm_name)
        if existing is None:
            existing = GovOwner(
                name=name,
                normalized_name=norm_name,
                display_name=display_name or name,
                owner_type="person" if owner_type == "user" else "team",
                role="owner",
                contact=email,
                source_provider=provider,
                field_origins={"display_name": provider, "contact": provider},
            )
            session.add(existing)
            await session.flush()
            await sync_owner_to_graph(session, existing)
            owner_cache[norm_name] = existing
            owners_imported += 1
        else:
            origins = dict(existing.field_origins or {})
            if display_name and origins.get("display_name") != "local":
                existing.display_name = display_name
                origins["display_name"] = provider
            if email and origins.get("contact") != "local":
                existing.contact = email
                origins["contact"] = provider
            existing.field_origins = origins
        return existing

    # 1. Import glossary terms (preserving local field edits)
    if adapter.capabilities.glossary:
        terms = await adapter.get_glossary_terms()
        for t in terms:
            norm_term = _norm(t.name)
            existing_term = await session.scalar(
                select(GovGlossaryTerm).where(
                    GovGlossaryTerm.normalized_name == norm_term,
                    GovGlossaryTerm.source_provider == provider,
                )
            )
            if existing_term is None:
                # Check if a locally edited term already exists under same normalized_name
                local_term = await session.scalar(
                    select(GovGlossaryTerm).where(
                        GovGlossaryTerm.normalized_name == norm_term,
                        GovGlossaryTerm.source_provider == "local",
                    )
                )
                if local_term is not None:
                    # Preserve local edits and surface pending catalog version without overwriting
                    origins = dict(local_term.field_origins or {})
                    pending = dict(local_term.pending_catalog_updates or {})
                    if (
                        t.description
                        and local_term.description
                        and t.description.strip() != local_term.description.strip()
                    ):
                        pending[provider] = {
                            "description": t.description,
                            "synonyms": list(t.synonyms),
                            "provider_asset_id": t.provider_asset_id,
                        }
                        local_term.pending_catalog_updates = pending
                        local_edits_preserved += 1
                        conflicts_flagged += 1
                        continue
                    if (
                        not local_term.description
                        and t.description
                        and origins.get("description") != "local"
                    ):
                        local_term.description = t.description
                        origins["description"] = provider
                        local_term.field_origins = origins
                    await sync_glossary_term_to_graph(session, local_term)
                    continue

                new_term = GovGlossaryTerm(
                    name=t.name,
                    normalized_name=norm_term,
                    glossary_name=t.glossary_name or "Business Glossary",
                    description=t.description,
                    synonyms=list(t.synonyms),
                    status="approved",
                    source_provider=provider,
                    provider_asset_id=t.provider_asset_id,
                    field_origins={
                        "description": provider,
                        "synonyms": provider,
                    },
                )
                session.add(new_term)
                await session.flush()
                await sync_glossary_term_to_graph(session, new_term)
                terms_imported += 1
            else:
                origins = dict(existing_term.field_origins or {})
                pending = dict(existing_term.pending_catalog_updates or {})
                if origins.get("description") == "local":
                    if (
                        t.description
                        and existing_term.description
                        and t.description.strip() != existing_term.description.strip()
                    ):
                        pending[provider] = {
                            "description": t.description,
                            "synonyms": list(t.synonyms),
                            "provider_asset_id": t.provider_asset_id,
                        }
                        existing_term.pending_catalog_updates = pending
                        local_edits_preserved += 1
                        conflicts_flagged += 1
                else:
                    if t.description is not None:
                        existing_term.description = t.description
                        origins["description"] = provider

                if origins.get("synonyms") == "local":
                    if list(t.synonyms) != list(existing_term.synonyms):
                        local_edits_preserved += 1
                else:
                    existing_term.synonyms = list(t.synonyms)
                    origins["synonyms"] = provider

                existing_term.field_origins = origins
                await sync_glossary_term_to_graph(session, existing_term)

    # 2. Import asset owners & tags (including column-level PII tags + pattern fallback)
    assets = await adapter.search_assets("", limit=100, offset=0)
    for asset in assets:
        norm_qn = normalize_qualified_name(asset.qualified_name)
        for owner in asset.owners:
            await _ensure_owner(owner.name, owner.display_name, owner.type, owner.email)

        asset_ckey = make_canonical_key("dataset", norm_qn)
        asset_node = await session.scalar(
            select(CGEntity).where(CGEntity.canonical_key == asset_ckey)
        )
        asset_sens = _tag_sensitivity(asset.tags)
        if asset_sens is not None:
            classifications_imported += await _upsert_classification(
                session=session,
                entity_id=asset_node.id if asset_node else None,
                qualified_name=norm_qn,
                sensitivity_class=asset_sens[0],
                pii_type=asset_sens[1],
                inferred=False,
                confidence=1.0,
                source_provider=provider,
                evidence={"tags": list(asset.tags)},
            )

        for field in asset.schema_fields:
            col_qn = f"{norm_qn}.{field.name.strip().lower()}"
            col_ckey = make_canonical_key("column", col_qn)
            col_node = await session.scalar(
                select(CGEntity).where(CGEntity.canonical_key == col_ckey)
            )
            if col_node is None and asset_node is not None:
                col_node = await upsert_cg_node(
                    session,
                    entity_type="column",
                    name=field.name,
                    qualified_name=col_qn,
                    canonical_key=col_ckey,
                    description=field.description,
                    attributes={"tags": list(field.tags)},
                    provider=provider,
                    provider_asset_id=f"{asset.provider_asset_id}:{field.name}",
                )

            col_sens = _tag_sensitivity(field.tags)
            if col_sens is not None:
                classifications_imported += await _upsert_classification(
                    session=session,
                    entity_id=col_node.id if col_node else None,
                    qualified_name=col_qn,
                    sensitivity_class=col_sens[0],
                    pii_type=col_sens[1],
                    inferred=False,
                    confidence=1.0,
                    source_provider=provider,
                    evidence={"tags": list(field.tags)},
                )
            else:
                inferred_pii = classify_column_pii(field.name, qualified_name=col_qn)
                if inferred_pii is not None:
                    classifications_imported += await _upsert_classification(
                        session=session,
                        entity_id=col_node.id if col_node else None,
                        qualified_name=col_qn,
                        sensitivity_class="pii",
                        pii_type=inferred_pii.pii_type,
                        inferred=True,
                        confidence=inferred_pii.confidence,
                        source_provider="pii_classifier",
                        evidence={"matched_column": field.name},
                    )

    await session.flush()
    return CatalogImportResponse(
        provider=provider,
        owners_imported=owners_imported,
        terms_imported=terms_imported,
        classifications_imported=classifications_imported,
        conflicts_flagged=conflicts_flagged,
        local_edits_preserved=local_edits_preserved,
    )


async def _upsert_classification(
    session: AsyncSession,
    *,
    entity_id: object,
    qualified_name: str,
    sensitivity_class: str,
    pii_type: str | None,
    inferred: bool,
    confidence: float,
    source_provider: str,
    evidence: dict[str, object],
) -> int:
    existing = await session.scalar(
        select(GovClassification).where(
            GovClassification.qualified_name == qualified_name,
            GovClassification.source_provider == source_provider,
        )
    )
    if existing is None:
        session.add(
            GovClassification(
                entity_id=entity_id,
                qualified_name=qualified_name,
                sensitivity_class=sensitivity_class,
                pii_type=pii_type,
                inferred=inferred,
                confidence=confidence,
                source_provider=source_provider,
                evidence=dict(evidence),
            )
        )
        return 1
    existing.entity_id = entity_id or existing.entity_id
    existing.sensitivity_class = sensitivity_class
    existing.pii_type = pii_type
    existing.inferred = inferred
    existing.confidence = confidence
    existing.evidence = dict(evidence)
    return 0
