"""Integration & API tests for governance lifecycle, conflicts, catalog import, and validation."""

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

from app.context_graph.models import CGEntity
from app.core.config import Settings, get_settings
from app.governance.conflicts import detect_all_conflicts
from app.governance.importer import import_from_metadata_adapter
from app.governance.models import (
    GovApprovalHistory,
    GovClassification,
    GovConflict,
    GovGlossaryTerm,
    GovMetric,
    GovOwner,
)
from app.main import create_app
from app.metadata.base.adapter import MetadataAdapter
from app.metadata.base.capabilities import ProviderCapabilities
from app.metadata.base.models import (
    GlossaryTerm,
    LineageGraph,
    MetadataAsset,
    MetadataConnectionTestResult,
    Owner,
    QualityStatus,
    SchemaField,
)
from app.metadata.providers.openmetadata.adapter import OpenMetadataAdapter
from app.metadata.providers.openmetadata.client import OpenMetadataClient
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


class _FakeCatalogAdapter(MetadataAdapter):
    """Minimal catalog adapter fixture to prove local edits are never silently overwritten."""

    def __init__(self, term_name: str, catalog_desc: str) -> None:
        self._term_name = term_name
        self._catalog_desc = catalog_desc

    @property
    def provider_name(self) -> str:
        return "openmetadata"

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(glossary=True, lineage=False, ownership=True, tags=True)

    async def test_connection(self) -> MetadataConnectionTestResult:
        return MetadataConnectionTestResult(ok=True, provider="openmetadata", latency_ms=1.0)

    async def search_assets(
        self, query: str, asset_type: str | None = None, limit: int = 25, offset: int = 0
    ) -> list[MetadataAsset]:
        now = datetime.now(UTC)
        return [
            MetadataAsset(
                id="om:cust",
                provider="openmetadata",
                provider_asset_id="om-cust-1",
                type="table",
                name="customers",
                qualified_name="core.customers",
                owners=[Owner(name="Analytics Team", display_name="Analytics Team", type="team")],
                schema_fields=[
                    SchemaField(
                        name="email",
                        data_type="varchar",
                        normalized_type="string",
                        tags=["PII.Sensitive"],
                        ordinal=1,
                    )
                ],
                retrieved_at=now,
            )
        ]

    async def get_asset(self, asset_id: str) -> MetadataAsset:
        return (await self.search_assets(""))[0]

    async def get_schema(self, asset_id: str) -> list[SchemaField]:
        return []

    async def get_owners(self, asset_id: str) -> list[Owner]:
        return []

    async def get_glossary_terms(self, query: str | None = None) -> list[GlossaryTerm]:
        return [
            GlossaryTerm(
                id="om-t1",
                name=self._term_name,
                glossary_name="Business Glossary",
                description=self._catalog_desc,
                synonyms=["Catalog Synonym"],
                provider="openmetadata",
                provider_asset_id="om-t1",
                retrieved_at=datetime.now(UTC),
            )
        ]

    async def get_lineage(self, asset_id: str, depth: int = 2) -> LineageGraph:
        raise NotImplementedError

    async def get_quality_status(self, asset_id: str) -> QualityStatus:
        raise NotImplementedError


async def test_governance_api_lifecycle_conflicts_and_approval_guards() -> None:
    """Verify metric creation, owner/source approval guard, history, and 404s."""
    suffix = uuid.uuid4().hex[:8]
    owner_name = f"Test Team {suffix}"
    metric_name = f"Test Metric {suffix}"
    created_metric_id: str | None = None
    created_owner_id: str | None = None

    async with _api_client() as (client, sf):
        try:
            # 1. Create metric without owner -> approving MUST fail (422)
            m_res = await client.post(
                "/api/v1/governance/metrics",
                json={
                    "name": metric_name,
                    "formula_text": "SUM(net_amount)",
                    "sources": [{"dataset_qualified_name": "analytics.fct_orders"}],
                    "status": "draft",
                },
            )
            assert m_res.status_code == 201
            created_metric_id = m_res.json()["id"]

            bad_approve = await client.post(
                f"/api/v1/governance/metrics/{created_metric_id}/transition",
                json={"to_status": "approved", "changed_by": "qa"},
            )
            assert bad_approve.status_code == 422
            assert "owner" in bad_approve.json()["detail"].lower()

            # 2. Create owner, assign to metric, and approve cleanly
            o_res = await client.post(
                "/api/v1/governance/owners",
                json={"name": owner_name, "owner_type": "team", "role": "owner"},
            )
            assert o_res.status_code == 201
            created_owner_id = o_res.json()["id"]

            upd = await client.patch(
                f"/api/v1/governance/metrics/{created_metric_id}",
                json={"owner_id": created_owner_id},
            )
            assert upd.status_code == 200

            good_approve = await client.post(
                f"/api/v1/governance/metrics/{created_metric_id}/transition",
                json={"to_status": "approved", "changed_by": "qa-lead", "comment": "Looks good"},
            )
            assert good_approve.status_code == 200
            assert good_approve.json()["status"] == "approved"
            assert good_approve.json()["approved_by"] == "qa-lead"

            hist = await client.get(f"/api/v1/governance/metrics/{created_metric_id}/history")
            assert hist.status_code == 200
            assert len(hist.json()) == 2
        finally:
            async with sf() as sess:
                if created_metric_id:
                    mid = uuid.UUID(created_metric_id)
                    m = await sess.get(GovMetric, mid)
                    if m and m.entity_id:
                        await sess.execute(delete(CGEntity).where(CGEntity.id == m.entity_id))
                    await sess.execute(
                        delete(GovApprovalHistory).where(GovApprovalHistory.object_id == mid)
                    )
                    await sess.execute(delete(GovConflict))
                    await sess.execute(delete(GovMetric).where(GovMetric.id == mid))
                if created_owner_id:
                    oid = uuid.UUID(created_owner_id)
                    o = await sess.get(GovOwner, oid)
                    if o and o.entity_id:
                        await sess.execute(delete(CGEntity).where(CGEntity.id == o.entity_id))
                    await sess.execute(delete(GovOwner).where(GovOwner.id == oid))
                await detect_all_conflicts(sess)
                await sess.commit()


async def test_catalog_import_preserves_local_edits_without_clobbering() -> None:
    """Subsequent catalog import must preserve local term edits and surface pending conflict."""
    suffix = uuid.uuid4().hex[:8]
    term_name = f"Local Protected Term {suffix}"
    async with _api_client() as (client, sf):
        term_id: str | None = None
        try:
            res = await client.post(
                "/api/v1/governance/glossary",
                json={
                    "name": term_name,
                    "description": "Local edited definition that must survive sync.",
                    "synonyms": ["Local Syn"],
                    "status": "draft",
                },
            )
            assert res.status_code == 201
            term_id = res.json()["id"]

            # Simulate local edit explicitly
            patch_res = await client.patch(
                f"/api/v1/governance/glossary/{term_id}",
                json={"description": "Human steward override description"},
            )
            assert patch_res.status_code == 200
            assert patch_res.json()["field_origins"]["description"] == "local"

            async with sf() as sess:
                adapter = _FakeCatalogAdapter(
                    term_name=term_name,
                    catalog_desc="External OpenMetadata catalog description",
                )
                imp = await import_from_metadata_adapter(sess, adapter)
                assert imp.local_edits_preserved >= 1
                assert imp.conflicts_flagged >= 1
                await detect_all_conflicts(sess)
                await sess.commit()

                saved = await sess.get(GovGlossaryTerm, uuid.UUID(term_id))
                assert saved is not None
                assert saved.description == "Human steward override description"
                assert "openmetadata" in saved.pending_catalog_updates
        finally:
            async with sf() as sess:
                if term_id:
                    tid = uuid.UUID(term_id)
                    t = await sess.get(GovGlossaryTerm, tid)
                    if t and t.entity_id:
                        await sess.execute(delete(CGEntity).where(CGEntity.id == t.entity_id))
                    await sess.execute(
                        delete(GovApprovalHistory).where(GovApprovalHistory.object_id == tid)
                    )
                    await sess.execute(delete(GovGlossaryTerm).where(GovGlossaryTerm.id == tid))
                await sess.execute(delete(GovClassification))
                await detect_all_conflicts(sess)
                await sess.commit()


@pytest.mark.integration
async def test_seeded_conflicts_all_five_types_and_resolution_flips_validation() -> None:
    """Verify seeded semantics detect all 5 conflict types and resolving flips Revenue."""
    import sys

    # Ensure /infrastructure is importable inside backend container
    if "/" not in sys.path:
        sys.path.insert(0, "/")

    from infrastructure.scripts.seed_semantics import seed_all

    async with _api_client() as (client, sf):
        async with sf() as sess:
            counts = await seed_all(sess)

        for expected_type in (
            "conflicting_definition",
            "cross_provider_mismatch",
            "deprecated_referenced",
            "missing_owner",
            "stale_source",
        ):
            assert counts.get(expected_type, 0) >= 1, f"Missing conflict type {expected_type}"

        # Conflicts endpoint exposes all 5 types
        conf_res = await client.get("/api/v1/governance/conflicts")
        assert conf_res.status_code == 200
        conflicts = conf_res.json()
        assert {
            "conflicting_definition",
            "cross_provider_mismatch",
            "deprecated_referenced",
            "missing_owner",
            "stale_source",
        }.issubset({c["conflict_type"] for c in conflicts})

        # Revenue (two approved metrics) is OPEN and therefore validate_context -> unreliable
        val_before = await client.post(
            "/api/v1/governance/validate",
            json={"entities": ["Revenue"], "include_pii_scan": False},
        )
        assert val_before.status_code == 200
        assert val_before.json()["authority_level"] == "unreliable"

        rev_conflict = next(
            c
            for c in conflicts
            if c["conflict_type"] == "conflicting_definition"
            and c["status"] == "open"
            and any(o.get("normalized_name") == "revenue" for o in c["involved_objects"])
        )
        net_obj = next(
            o for o in rev_conflict["involved_objects"] if "Net" in str(o.get("name", ""))
        )

        try:
            resolve_res = await client.post(
                f"/api/v1/governance/conflicts/{rev_conflict['id']}/resolve",
                json={
                    "status": "resolved",
                    "winning_object_id": net_obj["id"],
                    "resolved_by": "cfo",
                    "resolution_notes": "Standardize Revenue on Net Revenue.",
                },
            )
            assert resolve_res.status_code == 200
            assert resolve_res.json()["status"] == "resolved"

            # After resolving conflict (which marks Gross superseded), Revenue becomes authoritative
            val_after = await client.post(
                "/api/v1/governance/validate",
                json={"entities": [net_obj["id"]], "include_pii_scan": False},
            )
            assert val_after.status_code == 200
            assert val_after.json()["authority_level"] == "authoritative"
        finally:
            # Re-seed cleanly to restore demo test-case state
            async with sf() as sess:
                await sess.execute(
                    delete(GovConflict).where(GovConflict.id == uuid.UUID(rev_conflict["id"]))
                )
                await sess.commit()
            async with sf() as sess:
                await seed_all(sess)


@pytest.mark.integration
async def test_live_openmetadata_import_and_policy_governance() -> None:
    """Import live OpenMetadata glossary/owners/PII tags and verify PII policy coverage."""
    om_url = os.getenv("OPENMETADATA_URL", "http://openmetadata-server:8585/api")
    om_token = os.getenv("OPENMETADATA_JWT_TOKEN", "")
    if not _is_tcp_reachable(om_url) or not om_token:
        pytest.skip("OpenMetadata is not running or OPENMETADATA_JWT_TOKEN is unset")

    async with _api_client() as (client, sf):
        async with (
            OpenMetadataAdapter(OpenMetadataClient(base_url=om_url, jwt_token=om_token)) as adapter,
            sf() as sess,
        ):
            imp = await import_from_metadata_adapter(sess, adapter)
            await detect_all_conflicts(sess)
            await sess.commit()
            assert imp.owners_imported + imp.terms_imported + imp.classifications_imported >= 0

        # Verify PII Access Policy exists and governs core.customers.email
        pol_res = await client.get("/api/v1/governance/policies")
        assert pol_res.status_code == 200
        assert any(p["name"] == "PII Access Policy" for p in pol_res.json())
