"""Context graph synchronization service with provenance dedup and stale marking."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from uuid import UUID

import structlog
from sqlalchemy import and_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.context_graph.ingestion.canonical import (
    cap_raw_payload,
    compute_raw_hash,
    merge_attributes,
    merge_description,
)
from app.context_graph.ingestion.mappers import (
    EntityDraft,
    GraphBatch,
    RelationshipDraft,
    map_metadata_assets_to_graph,
    map_scan_result_to_graph,
)
from app.context_graph.models import CGEntity, CGProvenance, CGRelationship, CGSyncRun
from app.database.connection.manager import ConnectionManager
from app.database.connection.models import DataSource
from app.database.discovery.scanner import ScanResult, SchemaScanner
from app.metadata.base.adapter import MetadataAdapter
from app.metadata.base.models import GlossaryTerm, LineageGraph, MetadataAsset
from app.metadata.providers.factory import MetadataProviderFactory
from app.metadata.providers.models import MetadataProviderConfig

logger = structlog.get_logger("contextiq.context_graph.sync")


class GraphSyncService:
    """Synchronizes database adapters and metadata providers into PostgreSQL CECG."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        connection_manager: ConnectionManager,
        metadata_factory: MetadataProviderFactory,
        scan_cache: dict[UUID, ScanResult] | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.connection_manager = connection_manager
        self.metadata_factory = metadata_factory
        self.scan_cache = scan_cache if scan_cache is not None else {}

    async def sync_data_source(
        self,
        data_source_id: UUID,
        stale_after_seconds: int | None = None,
        scan_result: ScanResult | None = None,
    ) -> CGSyncRun:
        """Scan a registered data source (or use supplied ScanResult) and ingest into CECG."""
        started = time.perf_counter()
        async with self.session_factory() as session:
            ds = await session.get(DataSource, data_source_id)
            if ds is None:
                raise ValueError(f"DataSource '{data_source_id}' not found")

            run = CGSyncRun(
                target_kind="data_source",
                target_id=ds.id,
                target_name=ds.name,
                status="running",
            )
            session.add(run)
            await session.commit()
            await session.refresh(run)

        errors: list[str] = []
        try:
            scan = scan_result
            if scan is None:
                adapter = await self.connection_manager.get_adapter(ds)
                try:
                    scanner = SchemaScanner()
                    scan = await scanner.scan(adapter, data_source_id=ds.id)
                    self.scan_cache[ds.id] = scan
                finally:
                    await adapter.close()

            batch = map_scan_result_to_graph(scan, ds)
            async with self.session_factory() as session:
                counts = await self._persist_batch(
                    session,
                    batch,
                    stale_after_seconds=stale_after_seconds,
                    mark_stale_scope=("data_source", str(ds.id)),
                )
                await session.commit()
            return await self._finish_run(
                run.id,
                status="completed",
                counts=counts,
                errors=errors,
                elapsed_ms=(time.perf_counter() - started) * 1000.0,
            )
        except Exception as exc:
            logger.exception("sync_data_source_failed", data_source_id=str(data_source_id))
            errors.append(str(exc))
            return await self._finish_run(
                run.id,
                status="failed",
                counts=(0, 0, 0, 0),
                errors=errors,
                elapsed_ms=(time.perf_counter() - started) * 1000.0,
            )

    async def sync_metadata_provider(
        self,
        provider_id: UUID,
        stale_after_seconds: int | None = None,
        adapter_override: MetadataAdapter | None = None,
    ) -> CGSyncRun:
        """Fetch assets, glossary terms, and lineage from a metadata provider and ingest."""
        started = time.perf_counter()
        async with self.session_factory() as session:
            cfg = await session.get(MetadataProviderConfig, provider_id)
            if cfg is None:
                raise ValueError(f"MetadataProvider '{provider_id}' not found")
            provider_name = cfg.provider_type
            target_name = cfg.name
            run = CGSyncRun(
                target_kind="metadata_provider",
                target_id=cfg.id,
                target_name=target_name,
                status="running",
            )
            session.add(run)
            await session.commit()
            await session.refresh(run)

        errors: list[str] = []
        adapter = adapter_override or self.metadata_factory.build_from_config(cfg)
        owns_adapter = adapter_override is None
        try:
            (
                assets,
                lineage_graphs,
                glossary_terms,
                fetch_errors,
            ) = await self._collect_provider_data(adapter)
            errors.extend(fetch_errors)
            batch = map_metadata_assets_to_graph(
                assets=assets,
                lineage_graphs=lineage_graphs,
                glossary_terms=glossary_terms,
                provider_name=provider_name,
            )
            async with self.session_factory() as session:
                counts = await self._persist_batch(
                    session,
                    batch,
                    stale_after_seconds=stale_after_seconds,
                    mark_stale_scope=None,
                )
                await session.commit()
            return await self._finish_run(
                run.id,
                status="completed_with_warnings" if errors else "completed",
                counts=counts,
                errors=errors,
                elapsed_ms=(time.perf_counter() - started) * 1000.0,
            )
        except Exception as exc:
            logger.exception("sync_metadata_provider_failed", provider_id=str(provider_id))
            errors.append(str(exc))
            return await self._finish_run(
                run.id,
                status="failed",
                counts=(0, 0, 0, 0),
                errors=errors,
                elapsed_ms=(time.perf_counter() - started) * 1000.0,
            )
        finally:
            if owns_adapter:
                await adapter.close()

    async def sync_all(self, stale_after_seconds: int | None = None) -> list[CGSyncRun]:
        """Sync all active data sources followed by all active metadata providers."""
        async with self.session_factory() as session:
            ds_rows = (
                (await session.execute(select(DataSource).where(DataSource.is_active.is_(True))))
                .scalars()
                .all()
            )
            prov_rows = (
                (
                    await session.execute(
                        select(MetadataProviderConfig).where(
                            MetadataProviderConfig.is_active.is_(True)
                        )
                    )
                )
                .scalars()
                .all()
            )

        runs: list[CGSyncRun] = []
        for ds in ds_rows:
            runs.append(await self.sync_data_source(ds.id, stale_after_seconds=stale_after_seconds))
        for prov in prov_rows:
            runs.append(
                await self.sync_metadata_provider(prov.id, stale_after_seconds=stale_after_seconds)
            )
        return runs

    async def _collect_provider_data(
        self,
        adapter: MetadataAdapter,
    ) -> tuple[list[MetadataAsset], list[LineageGraph], list[GlossaryTerm], list[str]]:
        errors: list[str] = []
        assets: list[MetadataAsset] = []
        offset = 0
        page_size = 100
        while True:
            page = await adapter.search_assets("", limit=page_size, offset=offset)
            if not page:
                break
            assets.extend(page)
            if len(page) < page_size:
                break
            offset += page_size

        glossary_terms: list[GlossaryTerm] = []
        if adapter.capabilities.glossary:
            try:
                glossary_terms = await adapter.get_glossary_terms()
            except Exception as exc:
                errors.append(f"glossary_fetch_failed: {exc}")

        lineage_graphs: list[LineageGraph] = []
        if adapter.capabilities.lineage:
            for asset in assets:
                target_id = asset.provider_asset_id or asset.qualified_name
                try:
                    lineage_graphs.append(await adapter.get_lineage(target_id, depth=2))
                except Exception as exc:
                    errors.append(f"lineage_fetch_failed({asset.qualified_name}): {exc}")

        return assets, lineage_graphs, glossary_terms, errors

    async def _persist_batch(
        self,
        session: AsyncSession,
        batch: GraphBatch,
        stale_after_seconds: int | None,
        mark_stale_scope: tuple[str, str] | None,
    ) -> tuple[int, int, int, int]:
        now = datetime.now(UTC)
        canonical_keys = [e.canonical_key for e in batch.entities]
        existing_entities: dict[str, CGEntity] = {}
        if canonical_keys:
            rows = (
                (
                    await session.execute(
                        select(CGEntity).where(CGEntity.canonical_key.in_(canonical_keys))
                    )
                )
                .scalars()
                .all()
            )
            existing_entities = {row.canonical_key: row for row in rows}

        prov_added = 0
        upserted_entities = 0
        entity_map: dict[str, CGEntity] = {}
        entity_prov_drafts: list[tuple[CGEntity, EntityDraft]] = []

        for draft in batch.entities:
            entity = existing_entities.get(draft.canonical_key)
            if entity is None:
                desc, attrs = merge_description(
                    None,
                    dict(draft.attributes),
                    draft.description,
                    draft.provider,
                )
                entity = CGEntity(
                    type=draft.type,
                    name=draft.name,
                    qualified_name=draft.qualified_name,
                    description=desc,
                    status="active",
                    attributes=attrs,
                    canonical_key=draft.canonical_key,
                    last_synced_at=now,
                    last_seen_at=now,
                    stale_after_seconds=stale_after_seconds or 86400,
                )
                session.add(entity)
                existing_entities[draft.canonical_key] = entity
            else:
                merged_attrs = merge_attributes(entity.attributes, draft.attributes)
                desc, final_attrs = merge_description(
                    entity.description,
                    merged_attrs,
                    draft.description,
                    draft.provider,
                )
                entity.name = draft.name
                entity.qualified_name = draft.qualified_name
                entity.description = desc
                entity.attributes = final_attrs
                entity.status = "active"
                entity.last_synced_at = now
                entity.last_seen_at = now
                if stale_after_seconds is not None:
                    entity.stale_after_seconds = stale_after_seconds
            upserted_entities += 1
            entity_map[draft.canonical_key] = entity
            entity_prov_drafts.append((entity, draft))

        await session.flush()

        # Deduplicate provenance in bulk using existing (object_kind, object_id, provider, raw_hash)
        prov_added += await self._upsert_entity_provenance(session, entity_prov_drafts)

        rel_count, rel_prov_added = await self._persist_relationships(
            session, batch.relationships, entity_map, now
        )
        prov_added += rel_prov_added

        stale_marked = 0
        if mark_stale_scope is not None:
            scope_kind, scope_id = mark_stale_scope
            if scope_kind == "data_source":
                seen_keys = {e.canonical_key for e in batch.entities if e.scoped_to_sync}
                stale_marked = await self._mark_missing_data_source_entities_stale(
                    session, scope_id, seen_keys
                )

        return upserted_entities, rel_count, prov_added, stale_marked

    async def _upsert_entity_provenance(
        self,
        session: AsyncSession,
        drafts: list[tuple[CGEntity, EntityDraft]],
    ) -> int:
        candidates: list[tuple[CGEntity, EntityDraft, str]] = []
        tuples_to_check: list[tuple[str, UUID, str, str]] = []
        seen_in_batch: set[tuple[str, UUID, str, str]] = set()
        for entity, draft in drafts:
            raw_hash = compute_raw_hash(draft.raw_payload)
            key = ("entity", entity.id, draft.provider, raw_hash)
            if key in seen_in_batch:
                continue
            seen_in_batch.add(key)
            candidates.append((entity, draft, raw_hash))
            tuples_to_check.append(key)

        existing_tuples = await self._fetch_existing_provenance_keys(session, tuples_to_check)
        added = 0
        for entity, draft, raw_hash in candidates:
            key = ("entity", entity.id, draft.provider, raw_hash)
            if key in existing_tuples:
                continue
            session.add(
                CGProvenance(
                    object_kind="entity",
                    object_id=entity.id,
                    provider=draft.provider,
                    provider_asset_id=draft.provider_asset_id,
                    retrieval_path=draft.retrieval_path,
                    retrieved_at=draft.retrieved_at,
                    evidence=draft.evidence,
                    raw_hash=raw_hash,
                    raw_payload=cap_raw_payload(draft.raw_payload),
                )
            )
            added += 1
        return added

    async def _persist_relationships(
        self,
        session: AsyncSession,
        rel_drafts: list[RelationshipDraft],
        entity_map: dict[str, CGEntity],
        now: datetime,
    ) -> tuple[int, int]:
        missing_keys = {
            k for r in rel_drafts for k in (r.source_key, r.target_key) if k not in entity_map
        }
        if missing_keys:
            extra_rows = (
                (
                    await session.execute(
                        select(CGEntity).where(CGEntity.canonical_key.in_(missing_keys))
                    )
                )
                .scalars()
                .all()
            )
            for row in extra_rows:
                entity_map[row.canonical_key] = row

        resolved_drafts: list[tuple[UUID, UUID, RelationshipDraft]] = []
        for draft in rel_drafts:
            src = entity_map.get(draft.source_key)
            tgt = entity_map.get(draft.target_key)
            if src is None or tgt is None:
                continue
            resolved_drafts.append((src.id, tgt.id, draft))

        if not resolved_drafts:
            return 0, 0

        triples = list({(s_id, t_id, d.type) for s_id, t_id, d in resolved_drafts})
        existing_rels_rows = (
            (
                await session.execute(
                    select(CGRelationship).where(
                        tuple_(
                            CGRelationship.source_id,
                            CGRelationship.target_id,
                            CGRelationship.type,
                        ).in_(triples)
                    )
                )
            )
            .scalars()
            .all()
        )
        rel_by_triple: dict[tuple[UUID, UUID, str], CGRelationship] = {
            (r.source_id, r.target_id, r.type): r for r in existing_rels_rows
        }

        rel_prov_drafts: list[tuple[CGRelationship, RelationshipDraft]] = []
        upserted = 0
        for s_id, t_id, draft in resolved_drafts:
            triple = (s_id, t_id, draft.type)
            rel = rel_by_triple.get(triple)
            if rel is None:
                rel = CGRelationship(
                    source_id=s_id,
                    target_id=t_id,
                    type=draft.type,
                    attributes=dict(draft.attributes),
                    inferred=draft.inferred,
                    confidence=draft.confidence,
                    last_seen_at=now,
                )
                session.add(rel)
                rel_by_triple[triple] = rel
            else:
                rel.attributes = merge_attributes(rel.attributes, draft.attributes)
                rel.inferred = bool(rel.inferred and draft.inferred)
                rel.confidence = max(rel.confidence, draft.confidence)
                rel.last_seen_at = now
            upserted += 1
            rel_prov_drafts.append((rel, draft))

        await session.flush()

        candidates: list[tuple[CGRelationship, RelationshipDraft, str]] = []
        tuples_to_check: list[tuple[str, UUID, str, str]] = []
        seen_in_batch: set[tuple[str, UUID, str, str]] = set()
        for rel, draft in rel_prov_drafts:
            raw_hash = compute_raw_hash(draft.raw_payload)
            key = ("relationship", rel.id, draft.provider, raw_hash)
            if key in seen_in_batch:
                continue
            seen_in_batch.add(key)
            candidates.append((rel, draft, raw_hash))
            tuples_to_check.append(key)

        existing_tuples = await self._fetch_existing_provenance_keys(session, tuples_to_check)
        prov_added = 0
        for rel, draft, raw_hash in candidates:
            key = ("relationship", rel.id, draft.provider, raw_hash)
            if key in existing_tuples:
                continue
            session.add(
                CGProvenance(
                    object_kind="relationship",
                    object_id=rel.id,
                    provider=draft.provider,
                    provider_asset_id=draft.provider_asset_id,
                    retrieval_path=draft.retrieval_path,
                    retrieved_at=draft.retrieved_at,
                    evidence=draft.evidence,
                    raw_hash=raw_hash,
                    raw_payload=cap_raw_payload(draft.raw_payload),
                )
            )
            prov_added += 1

        return upserted, prov_added

    async def _fetch_existing_provenance_keys(
        self,
        session: AsyncSession,
        keys: list[tuple[str, UUID, str, str]],
    ) -> set[tuple[str, UUID, str, str]]:
        if not keys:
            return set()
        existing: set[tuple[str, UUID, str, str]] = set()
        chunk_size = 500
        for i in range(0, len(keys), chunk_size):
            chunk = keys[i : i + chunk_size]
            rows = (
                await session.execute(
                    select(
                        CGProvenance.object_kind,
                        CGProvenance.object_id,
                        CGProvenance.provider,
                        CGProvenance.raw_hash,
                    ).where(
                        tuple_(
                            CGProvenance.object_kind,
                            CGProvenance.object_id,
                            CGProvenance.provider,
                            CGProvenance.raw_hash,
                        ).in_(chunk)
                    )
                )
            ).all()
            existing.update((r[0], r[1], r[2], r[3]) for r in rows)
        return existing

    async def _mark_missing_data_source_entities_stale(
        self,
        session: AsyncSession,
        data_source_id: str,
        seen_keys: set[str],
    ) -> int:
        # Only dataset/column nodes tied exclusively or scoped to this data source become stale
        # if they disappeared from its full scan.
        rows = (
            (
                await session.execute(
                    select(CGEntity).where(
                        and_(
                            CGEntity.type.in_(("dataset", "column")),
                            CGEntity.status == "active",
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        marked = 0
        for entity in rows:
            ds_list = list(entity.attributes.get("data_sources") or [])
            if data_source_id not in ds_list:
                continue
            if entity.canonical_key not in seen_keys:
                remaining = [d for d in ds_list if d != data_source_id]
                if not remaining:
                    entity.status = "stale"
                    marked += 1
                else:
                    entity.attributes = {**entity.attributes, "data_sources": remaining}
        return marked

    async def _finish_run(
        self,
        run_id: UUID,
        status: str,
        counts: tuple[int, int, int, int],
        errors: list[str],
        elapsed_ms: float,
    ) -> CGSyncRun:
        async with self.session_factory() as session:
            run = await session.get(CGSyncRun, run_id)
            if run is None:
                raise RuntimeError(f"SyncRun '{run_id}' disappeared")
            run.status = status
            run.entities_upserted = counts[0]
            run.relationships_upserted = counts[1]
            run.provenance_added = counts[2]
            run.stale_marked = counts[3]
            run.errors = errors
            run.finished_at = datetime.now(UTC)
            run.duration_ms = round(elapsed_ms, 2)
            await session.commit()
            await session.refresh(run)
            return run
