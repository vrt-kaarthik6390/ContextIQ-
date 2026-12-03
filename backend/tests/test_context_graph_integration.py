"""Integration tests for CECG sync, multi-source resolution, cycles, staleness, and 10k perf."""

from __future__ import annotations

import os
import socket
import uuid
from datetime import UTC, datetime
from urllib.parse import urlparse

import pytest
from sqlalchemy import delete, select

from app.context_graph import repository
from app.context_graph.ingestion.sync import GraphSyncService
from app.context_graph.models import CGEntity, CGProvenance, CGRelationship, CGSyncRun
from app.core.config import Settings, get_settings
from app.database.base.capabilities import DatabaseCapabilities
from app.database.base.models import ColumnInfo, SchemaInfo, TableSchema
from app.database.connection.manager import ConnectionManager
from app.database.connection.models import DataSource
from app.database.connection.registry import create_default_registry
from app.database.connection.secrets import SecretsCipher
from app.database.discovery.scanner import ScanResult
from app.db.session import create_engine, create_session_factory
from app.metadata.providers.factory import MetadataProviderFactory
from app.metadata.providers.models import MetadataProviderConfig
from app.metadata.providers.openmetadata.adapter import OpenMetadataAdapter
from app.metadata.providers.openmetadata.client import OpenMetadataClient


def _is_tcp_reachable(url_or_dsn: str, timeout: float = 1.0) -> bool:
    cleaned = url_or_dsn.replace("postgresql+asyncpg://", "postgresql://")
    parsed = urlparse(cleaned)
    host = parsed.hostname or "localhost"
    port = parsed.port or 5432
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _make_runtime() -> tuple[object, object, GraphSyncService]:
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        DATABASE_URL=os.getenv("DATABASE_URL") or get_settings().DATABASE_URL,
    )
    if not _is_tcp_reachable(settings.DATABASE_URL):
        pytest.skip("ContextIQ app PostgreSQL is not reachable")

    engine = create_engine(settings.DATABASE_URL)
    session_factory = create_session_factory(engine)
    cipher = SecretsCipher(settings.SECRETS_ENCRYPTION_KEY or SecretsCipher.generate_key())
    conn_mgr = ConnectionManager(registry=create_default_registry(), cipher=cipher)
    scan_cache: dict = {}
    meta_factory = MetadataProviderFactory(
        cipher=cipher,
        session_factory=session_factory,
        connection_manager=conn_mgr,
        scan_cache=scan_cache,
    )
    sync_service = GraphSyncService(
        session_factory=session_factory,
        connection_manager=conn_mgr,
        metadata_factory=meta_factory,
        scan_cache=scan_cache,
    )
    return engine, session_factory, sync_service


@pytest.mark.integration
async def test_sync_demo_sources_and_openmetadata_multi_source_resolution() -> None:
    """Sync demo-pg, demo-mysql, and OpenMetadata; verify shared canonical_key and lineage."""
    engine, session_factory, sync_service = _make_runtime()
    temp_om_id: uuid.UUID | None = None
    try:
        async with session_factory() as session:
            ds_rows = (
                (await session.execute(select(DataSource).where(DataSource.is_active.is_(True))))
                .scalars()
                .all()
            )
            om_cfg = (
                (
                    await session.execute(
                        select(MetadataProviderConfig).where(
                            MetadataProviderConfig.provider_type == "openmetadata",
                            MetadataProviderConfig.is_active.is_(True),
                        )
                    )
                )
                .scalars()
                .first()
            )

        if len(ds_rows) < 2:
            pytest.skip("Expected demo-pg and demo-mysql registered in data_sources")

        for ds in ds_rows:
            run = await sync_service.sync_data_source(ds.id)
            assert run.status == "completed"
            assert run.entities_upserted > 0

        # Idempotent second sync on first data source should add zero duplicate provenance rows
        repeat_run = await sync_service.sync_data_source(ds_rows[0].id)
        assert repeat_run.status == "completed"
        assert repeat_run.provenance_added == 0

        om_url = (
            om_cfg.base_url
            if om_cfg and om_cfg.base_url
            else os.getenv("OPENMETADATA_URL", "http://openmetadata-server:8585/api")
        )
        if not _is_tcp_reachable(om_url):
            om_url = "http://localhost:8585/api"
        om_token = os.getenv("OPENMETADATA_JWT_TOKEN", "")
        if not _is_tcp_reachable(om_url) or (om_cfg is None and not om_token):
            pytest.skip("OpenMetadata is not reachable or OPENMETADATA_JWT_TOKEN is unset")

        if om_cfg is None:
            temp_om_id = uuid.uuid4()
            cipher = sync_service.metadata_factory.cipher
            async with session_factory() as session:
                session.add(
                    MetadataProviderConfig(
                        id=temp_om_id,
                        name=f"test-om-cg-{uuid.uuid4().hex[:6]}",
                        provider_type="openmetadata",
                        base_url=om_url,
                        encrypted_token=cipher.encrypt(om_token),
                        options={},
                        is_active=False,
                    )
                )
                await session.commit()
            target_om_id = temp_om_id
        else:
            target_om_id = om_cfg.id

        async with OpenMetadataAdapter(
            OpenMetadataClient(
                base_url=om_url,
                jwt_token=om_token
                or sync_service.metadata_factory.cipher.decrypt(om_cfg.encrypted_token or ""),  # type: ignore[union-attr]
            )
        ) as om:
            om_run = await sync_service.sync_metadata_provider(target_om_id, adapter_override=om)
            assert om_run.status in ("completed", "completed_with_warnings")

        async with session_factory() as session:
            customers = await repository.get_entity_by_canonical_key(
                session, "dataset:core.customers"
            )
            assert customers is not None
            prov = await repository.get_provenance_for_object(session, "entity", customers.id)
            providers = {p.provider for p in prov}
            assert "mysql_adapter" in providers
            assert "postgresql_adapter" in providers or "postgres_adapter" in providers
            assert "openmetadata" in providers

            mau = await repository.get_entity_by_canonical_key(
                session, "dataset:analytics.monthly_active_users"
            )
            assert mau is not None
            _, nodes, _, _ = await repository.traverse_lineage(
                session, mau.id, direction="upstream", max_depth=5
            )
            upstream_keys = {n.canonical_key for n in nodes}
            assert "dataset:analytics.fact_user_activity" in upstream_keys
            assert "dataset:raw.raw_events" in upstream_keys
    finally:
        if temp_om_id is not None:
            async with session_factory() as session:
                await session.execute(delete(CGSyncRun).where(CGSyncRun.target_id == temp_om_id))
                await session.execute(
                    delete(MetadataProviderConfig).where(MetadataProviderConfig.id == temp_om_id)
                )
                await session.commit()
        await sync_service.connection_manager.close_all()
        await engine.dispose()


@pytest.mark.integration
async def test_recursive_cte_terminates_cleanly_on_cycles() -> None:
    """Synthetic A->B->C->A cycle must terminate cleanly via visited array cycle guard."""
    engine, session_factory, _ = _make_runtime()
    suffix = uuid.uuid4().hex[:8]
    a_id, b_id, c_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ids = [a_id, b_id, c_id]
    try:
        async with session_factory() as session:
            now = datetime.now(UTC)
            for idx, (eid, label) in enumerate(((a_id, "a"), (b_id, "b"), (c_id, "c"))):
                session.add(
                    CGEntity(
                        id=eid,
                        type="dataset",
                        name=f"cycle_{label}_{suffix}",
                        qualified_name=f"cycle_test.cycle_{label}_{suffix}",
                        status="active",
                        attributes={},
                        canonical_key=f"dataset:cycle_test.cycle_{label}_{suffix}_{idx}",
                        last_synced_at=now,
                        last_seen_at=now,
                    )
                )
            session.add_all(
                [
                    CGRelationship(source_id=a_id, target_id=b_id, type="DERIVED_FROM"),
                    CGRelationship(source_id=b_id, target_id=c_id, type="DERIVED_FROM"),
                    CGRelationship(source_id=c_id, target_id=a_id, type="DERIVED_FROM"),
                ]
            )
            await session.commit()

            root, nodes, paths, _ = await repository.traverse_lineage(
                session, a_id, direction="upstream", max_depth=10
            )
            assert root is not None
            found_ids = {n.id for n in nodes}
            assert found_ids == {b_id, c_id}
            assert len(paths) == 2
    finally:
        async with session_factory() as session:
            await session.execute(delete(CGEntity).where(CGEntity.id.in_(ids)))
            await session.commit()
        await engine.dispose()


@pytest.mark.integration
async def test_stale_marking_when_table_disappears_across_syncs() -> None:
    """Entities missing from a full data source scan transition to status='stale'."""
    engine, session_factory, sync_service = _make_runtime()
    ds_id = uuid.uuid4()
    suffix = uuid.uuid4().hex[:8]
    t1_name = f"keep_tbl_{suffix}"
    t2_name = f"drop_tbl_{suffix}"
    cipher = SecretsCipher(SecretsCipher.generate_key())
    try:
        async with session_factory() as session:
            ds = DataSource(
                id=ds_id,
                name=f"stale-test-{suffix}",
                dialect="postgresql",
                host="localhost",
                port=5432,
                database=f"stale_db_{suffix}",
                username="ro",
                encrypted_password=cipher.encrypt("pw"),
                is_active=False,
            )
            session.add(ds)
            await session.commit()

        def _make_scan(include_drop_tbl: bool) -> ScanResult:
            tables = [
                TableSchema(
                    schema_name=f"stale_s_{suffix}",
                    table_name=t1_name,
                    kind="table",
                    columns=[
                        ColumnInfo(
                            name="id",
                            data_type="integer",
                            normalized_type="integer",
                            nullable=False,
                            is_pk=True,
                            ordinal=1,
                        )
                    ],
                    primary_keys=["id"],
                    foreign_keys=[],
                )
            ]
            if include_drop_tbl:
                tables.append(
                    TableSchema(
                        schema_name=f"stale_s_{suffix}",
                        table_name=t2_name,
                        kind="table",
                        columns=[
                            ColumnInfo(
                                name="id",
                                data_type="integer",
                                normalized_type="integer",
                                nullable=False,
                                is_pk=True,
                                ordinal=1,
                            )
                        ],
                        primary_keys=["id"],
                        foreign_keys=[],
                    )
                )
            return ScanResult(
                data_source_id=ds_id,
                dialect="postgresql",
                capabilities=DatabaseCapabilities(dialect="postgresql"),
                schemas=[SchemaInfo(name=f"stale_s_{suffix}")],
                tables=tables,
                views=[],
                relationships=[],
                warnings=[],
                elapsed_ms=5.0,
                scanned_at=datetime.now(UTC),
            )

        run1 = await sync_service.sync_data_source(ds_id, scan_result=_make_scan(True))
        assert run1.status == "completed"
        assert run1.stale_marked == 0

        run2 = await sync_service.sync_data_source(ds_id, scan_result=_make_scan(False))
        assert run2.status == "completed"
        assert run2.stale_marked >= 2  # table + its column

        async with session_factory() as session:
            dropped = await repository.get_entity_by_canonical_key(
                session, f"dataset:stale_s_{suffix}.{t2_name}"
            )
            kept = await repository.get_entity_by_canonical_key(
                session, f"dataset:stale_s_{suffix}.{t1_name}"
            )
            assert dropped is not None and dropped.status == "stale"
            assert kept is not None and kept.status == "active"

            freshness = await repository.build_freshness_report(session, limit_stale=500)
            assert any(item.entity.id == dropped.id for item in freshness.stale_items)
    finally:
        async with session_factory() as session:
            await session.execute(
                delete(CGEntity).where(CGEntity.qualified_name.like(f"%stale%{suffix}%"))
            )
            await session.execute(delete(CGSyncRun).where(CGSyncRun.target_id == ds_id))
            await session.execute(delete(DataSource).where(DataSource.id == ds_id))
            await session.commit()
        await engine.dispose()


@pytest.mark.integration
async def test_ten_thousand_node_lineage_performance_sanity() -> None:
    """Measure multi-hop recursive CTE traversal on a 10,000-node PostgreSQL graph."""
    engine, session_factory, _ = _make_runtime()
    prefix = f"perf_{uuid.uuid4().hex[:6]}"
    node_count = 10_000
    now = datetime.now(UTC)
    node_ids = [uuid.uuid4() for _ in range(node_count)]

    try:
        async with session_factory() as session:
            entities = [
                CGEntity(
                    id=node_ids[i],
                    type="dataset",
                    name=f"{prefix}_{i}",
                    qualified_name=f"{prefix}.t_{i}",
                    status="active",
                    attributes={},
                    canonical_key=f"dataset:{prefix}.t_{i}",
                    last_synced_at=now,
                    last_seen_at=now,
                )
                for i in range(node_count)
            ]
            # Build 10,000 nodes arranged as depth-8 fan-out branches plus chain links
            rels = [
                CGRelationship(
                    source_id=node_ids[i],
                    target_id=node_ids[(i - 1) // 4],
                    type="DERIVED_FROM",
                    attributes={},
                    inferred=False,
                    confidence=1.0,
                )
                for i in range(1, node_count)
            ]
            session.add_all(entities)
            await session.flush()
            session.add_all(rels)
            await session.commit()

            # Upstream from a deep leaf (8 hops to root) + downstream from root (depth 5)
            leaf_idx = 5000
            _, up_nodes, _, up_ms = await repository.traverse_lineage(
                session, node_ids[leaf_idx], direction="upstream", max_depth=8
            )
            _, down_nodes, _, down_ms = await repository.traverse_lineage(
                session, node_ids[0], direction="downstream", max_depth=5
            )
            print(
                f"\n[PERF 10k nodes] upstream_8hop_ms={up_ms} (nodes={len(up_nodes)}), "
                f"downstream_5hop_ms={down_ms} (nodes={len(down_nodes)})"
            )
            assert len(up_nodes) >= 5
            assert len(down_nodes) >= 100
            assert up_ms < 2000.0
            assert down_ms < 2000.0
    finally:
        async with session_factory() as session:
            await session.execute(
                delete(CGProvenance).where(
                    CGProvenance.object_kind == "entity",
                    CGProvenance.object_id.in_(node_ids),
                )
            )
            await session.execute(
                delete(CGEntity).where(CGEntity.qualified_name.like(f"{prefix}.%"))
            )
            await session.commit()
        await engine.dispose()
