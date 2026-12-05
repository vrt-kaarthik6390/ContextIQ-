"""API integration tests for /api/v1/context/* endpoints."""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx
import pytest
from sqlalchemy import delete

from app.context_graph.models import CGEntity, CGProvenance, CGRelationship
from app.core.config import Settings, get_settings
from app.main import create_app
from tests.auth_helpers import auth_headers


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


@asynccontextmanager
async def _api_client() -> AsyncIterator[tuple[httpx.AsyncClient, object]]:
    db_url = os.getenv("DATABASE_URL") or get_settings().DATABASE_URL
    if not _is_tcp_reachable(db_url):
        pytest.skip("ContextIQ app PostgreSQL is not reachable")

    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL=db_url)
    app = create_app(settings=settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=auth_headers(app)
        ) as client:
            yield client, app.state.db_session_factory


async def test_context_api_entities_neighbors_lineage_impact_freshness() -> None:
    """Exercise /api/v1/context/* search, detail, neighbors, lineage, impact, and 404s."""
    suffix = uuid.uuid4().hex[:8]
    raw_id = uuid.uuid4()
    fct_id = uuid.uuid4()
    metric_id = uuid.uuid4()
    created_ids = [raw_id, fct_id, metric_id]

    async with _api_client() as (client, session_factory):
        now = datetime.now(UTC)
        async with session_factory() as session:
            e_raw = CGEntity(
                id=raw_id,
                type="dataset",
                name=f"api_raw_{suffix}",
                qualified_name=f"api_test.api_raw_{suffix}",
                description="API raw test table",
                status="active",
                attributes={},
                canonical_key=f"dataset:api_test.api_raw_{suffix}",
                last_synced_at=now,
                last_seen_at=now,
            )
            e_fct = CGEntity(
                id=fct_id,
                type="dataset",
                name=f"api_fct_{suffix}",
                qualified_name=f"api_test.api_fct_{suffix}",
                description="API fact table",
                status="active",
                attributes={},
                canonical_key=f"dataset:api_test.api_fct_{suffix}",
                last_synced_at=now,
                last_seen_at=now,
            )
            e_metric = CGEntity(
                id=metric_id,
                type="business_metric",
                name=f"api_kpi_{suffix}",
                qualified_name=f"api_test.api_kpi_{suffix}",
                description="API KPI metric",
                status="active",
                attributes={},
                canonical_key=f"business_metric:api_test.api_kpi_{suffix}",
                last_synced_at=now,
                last_seen_at=now,
            )
            rel1 = CGRelationship(
                source_id=fct_id,
                target_id=raw_id,
                type="DERIVED_FROM",
                attributes={},
                inferred=False,
                confidence=1.0,
            )
            rel2 = CGRelationship(
                source_id=metric_id,
                target_id=fct_id,
                type="COMPUTED_FROM",
                attributes={},
                inferred=False,
                confidence=1.0,
            )
            session.add_all([e_raw, e_fct, e_metric, rel1, rel2])
            await session.flush()
            session.add(
                CGProvenance(
                    object_kind="entity",
                    object_id=raw_id,
                    provider="local_registry",
                    provider_asset_id=f"local:api_raw_{suffix}",
                    retrieval_path="native",
                    retrieved_at=now,
                    evidence={"test": True},
                    raw_hash=uuid.uuid4().hex,
                    raw_payload={"name": e_raw.name},
                )
            )
            await session.commit()

        try:
            search_res = await client.get(
                "/api/v1/context/entities",
                params={"q": f"api_raw_{suffix}", "type": "dataset"},
            )
            assert search_res.status_code == 200
            search_body = search_res.json()
            assert search_body["total"] >= 1
            assert any(item["id"] == str(raw_id) for item in search_body["items"])

            detail_res = await client.get(f"/api/v1/context/entities/{raw_id}")
            assert detail_res.status_code == 200
            detail_body = detail_res.json()
            assert detail_body["canonical_key"] == f"dataset:api_test.api_raw_{suffix}"
            assert len(detail_body["provenance"]) == 1

            neighbors_res = await client.get(f"/api/v1/context/entities/{fct_id}/neighbors")
            assert neighbors_res.status_code == 200
            neighbor_keys = {item["entity"]["canonical_key"] for item in neighbors_res.json()}
            assert f"dataset:api_test.api_raw_{suffix}" in neighbor_keys
            assert f"business_metric:api_test.api_kpi_{suffix}" in neighbor_keys

            up_res = await client.get(
                f"/api/v1/context/lineage/{metric_id}",
                params={"direction": "upstream", "max_depth": 5},
            )
            assert up_res.status_code == 200
            up_keys = {n["canonical_key"] for n in up_res.json()["nodes"]}
            assert f"dataset:api_test.api_fct_{suffix}" in up_keys
            assert f"dataset:api_test.api_raw_{suffix}" in up_keys

            impact_res = await client.get(f"/api/v1/context/impact/{raw_id}")
            assert impact_res.status_code == 200
            impact_body = impact_res.json()
            assert impact_body["total_impacted"] == 2
            assert len(impact_body["datasets"]) == 1
            assert len(impact_body["business_metrics"]) == 1

            fresh_res = await client.get("/api/v1/context/freshness")
            assert fresh_res.status_code == 200
            assert fresh_res.json()["total_entities"] >= 3

            runs_res = await client.get("/api/v1/context/sync-runs")
            assert runs_res.status_code == 200

            missing_id = uuid.uuid4()
            assert (await client.get(f"/api/v1/context/entities/{missing_id}")).status_code == 404
            assert (
                await client.post(
                    "/api/v1/context/sync",
                    json={"data_source_id": str(missing_id)},
                )
            ).status_code == 404
        finally:
            async with session_factory() as session:
                await session.execute(
                    delete(CGProvenance).where(
                        CGProvenance.object_kind == "entity",
                        CGProvenance.object_id.in_(created_ids),
                    )
                )
                await session.execute(delete(CGEntity).where(CGEntity.id.in_(created_ids)))
                await session.commit()
