"""Live OpenMetadata, LocalRegistry no-catalog, and provider interchangeability tests."""

from __future__ import annotations

import os
import socket
import uuid
from datetime import datetime
from urllib.parse import urlparse

import pytest

from app.core.config import Settings, get_settings
from app.database.connection.manager import ConnectionManager
from app.database.connection.models import DataSource
from app.database.connection.registry import create_default_registry
from app.database.connection.secrets import SecretsCipher
from app.db.session import create_engine, create_session_factory
from app.metadata.base.adapter import MetadataAdapter, UnsupportedOperation
from app.metadata.base.models import MetadataAsset
from app.metadata.providers.datahub.adapter import DataHubAdapter
from app.metadata.providers.datahub.client import DataHubClient
from app.metadata.providers.openmetadata.adapter import OpenMetadataAdapter
from app.metadata.providers.openmetadata.client import OpenMetadataClient
from app.metadata.registry.local_registry import LocalRegistryAdapter
from app.metadata.registry.models import (
    RegistryAsset,
    RegistryGlossaryTerm,
    RegistryOwner,
)
from tests.fixtures.datahub_fixtures import build_datahub_mock_transport


def _resolve_om_url() -> str:
    return os.getenv("OPENMETADATA_URL", "http://localhost:8585/api")


def _is_tcp_reachable(url: str, timeout: float = 1.0) -> bool:
    parsed = urlparse(url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 8585
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _resolve_app_db_url() -> str:
    return os.getenv("DATABASE_URL") or get_settings().DATABASE_URL


def _make_openmetadata_adapter_or_skip() -> OpenMetadataAdapter:
    token = os.getenv("OPENMETADATA_JWT_TOKEN", "")
    url = _resolve_om_url()
    if not token or not _is_tcp_reachable(url):
        pytest.skip("OpenMetadata is not running or OPENMETADATA_JWT_TOKEN is unset")
    return OpenMetadataAdapter(OpenMetadataClient(base_url=url, jwt_token=token))


@pytest.mark.integration
@pytest.mark.requires_openmetadata
async def test_openmetadata_live_demo_catalog_expectations() -> None:
    """Verify seeded OpenMetadata catalog: MAU search, owner, glossary, lineage, PII tags."""
    async with _make_openmetadata_adapter_or_skip() as adapter:
        conn = await adapter.test_connection()
        assert conn.ok is True

        hits = await adapter.search_assets("monthly_active_users")
        mau_hit = next(
            (h for h in hits if h.qualified_name == "analytics.monthly_active_users"),
            None,
        )
        assert mau_hit is not None

        mau = await adapter.get_asset(mau_hit.id)
        assert mau.provider == "openmetadata"
        assert mau.qualified_name == "analytics.monthly_active_users"
        assert any(o.name == "Analytics Team" for o in mau.owners)
        assert any(t.name == "Active User" for t in mau.glossary_terms)

        lineage = await adapter.get_lineage(mau.id, depth=2)
        upstream_qns = {e.source_qualified_name for e in lineage.edges if e.direction == "upstream"}
        assert "analytics.fact_user_activity" in upstream_qns

        customers = await adapter.get_asset("core.customers")
        email_col = next(c for c in customers.schema_fields if c.name == "email")
        assert "PII.Sensitive" in email_col.tags


@pytest.mark.integration
async def test_no_catalog_local_registry_without_external_providers() -> None:
    """With no external metadata provider configured, LocalRegistry serves demo tables."""
    db_url = _resolve_app_db_url()
    settings = Settings(_env_file=None, APP_ENV="test", DATABASE_URL=db_url)
    cipher = SecretsCipher(settings.SECRETS_ENCRYPTION_KEY or os.environ["SECRETS_ENCRYPTION_KEY"])
    engine = create_engine(db_url)
    session_factory = create_session_factory(engine)
    conn_mgr = ConnectionManager(registry=create_default_registry(), cipher=cipher)

    # Ensure demo-postgres exists temporarily if not yet registered
    created_ds_id: uuid.UUID | None = None
    try:
        async with session_factory() as session:
            from sqlalchemy import select

            existing = await session.scalar(
                select(DataSource).where(DataSource.dialect == "postgres")
            )
            if existing is None:
                ds = DataSource(
                    name=f"nocatalog-pg-{uuid.uuid4().hex[:6]}",
                    dialect="postgres",
                    host=os.getenv("DEMO_PG_HOST", "localhost"),
                    port=int(os.getenv("DEMO_PG_PORT", "5434")),
                    database=os.getenv("DEMO_PG_DB", "demo_ecommerce"),
                    username=os.getenv("DEMO_RO_USER", "contextiq_ro"),
                    encrypted_password=cipher.encrypt(os.environ["DEMO_RO_PASSWORD"]),
                    options={"read_only": True},
                )
                session.add(ds)
                await session.commit()
                await session.refresh(ds)
                created_ds_id = ds.id

        adapter = LocalRegistryAdapter(
            session_factory=session_factory,
            connection_manager=conn_mgr,
        )
        hits = await adapter.search_assets("monthly_active_users")
        assert any(h.qualified_name == "analytics.monthly_active_users" for h in hits)

        customers = await adapter.get_asset("core.customers")
        assert customers.provider == "local_registry"
        assert customers.qualified_name == "core.customers"
        assert any(f.name == "email" for f in customers.schema_fields)
        assert customers.raw

        with pytest.raises(UnsupportedOperation):
            await adapter.get_lineage("core.customers")
    finally:
        if created_ds_id is not None:
            async with session_factory() as session:
                ds_obj = await session.get(DataSource, created_ds_id)
                if ds_obj is not None:
                    await session.delete(ds_obj)
                    await session.commit()
        await conn_mgr.close_all()
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.requires_openmetadata
@pytest.mark.parametrize("provider_kind", ["openmetadata", "datahub", "local_registry"])
async def test_interchangeability_across_providers(provider_kind: str) -> None:
    """Parametrized suite verifying consistent normalized shapes across all 3 providers."""
    adapter: MetadataAdapter
    cleanup_cb = None

    if provider_kind == "openmetadata":
        adapter = _make_openmetadata_adapter_or_skip()
    elif provider_kind == "datahub":
        adapter = DataHubAdapter(
            DataHubClient(
                base_url="http://datahub.mock",
                token="mock-token",
                transport=build_datahub_mock_transport(),
            )
        )
    else:
        db_url = _resolve_app_db_url()
        cipher = SecretsCipher(os.environ["SECRETS_ENCRYPTION_KEY"])
        engine = create_engine(db_url)
        session_factory = create_session_factory(engine)
        conn_mgr = ConnectionManager(registry=create_default_registry(), cipher=cipher)

        created_ids: dict[str, uuid.UUID] = {}
        async with session_factory() as session:
            from sqlalchemy import select

            ds = await session.scalar(select(DataSource).where(DataSource.dialect == "postgres"))
            if ds is None:
                ds = DataSource(
                    name=f"interchange-pg-{uuid.uuid4().hex[:6]}",
                    dialect="postgres",
                    host=os.getenv("DEMO_PG_HOST", "localhost"),
                    port=int(os.getenv("DEMO_PG_PORT", "5434")),
                    database=os.getenv("DEMO_PG_DB", "demo_ecommerce"),
                    username=os.getenv("DEMO_RO_USER", "contextiq_ro"),
                    encrypted_password=cipher.encrypt(os.environ["DEMO_RO_PASSWORD"]),
                    options={"read_only": True},
                )
                session.add(ds)
                await session.commit()
                await session.refresh(ds)
                created_ids["ds"] = ds.id

            owner = await session.scalar(
                select(RegistryOwner).where(RegistryOwner.name == "Analytics Team")
            )
            if owner is None:
                owner = RegistryOwner(name="Analytics Team", owner_type="team")
                session.add(owner)
                await session.commit()
                await session.refresh(owner)
                created_ids["owner"] = owner.id

            term = await session.scalar(
                select(RegistryGlossaryTerm).where(RegistryGlossaryTerm.name == "Active User")
            )
            if term is None:
                term = RegistryGlossaryTerm(
                    name="Active User",
                    glossary_name="Business Glossary",
                    description="Distinct active user",
                )
                session.add(term)
                await session.commit()
                await session.refresh(term)
                created_ids["term"] = term.id

            reg_asset = RegistryAsset(
                data_source_id=ds.id,
                schema_name="analytics",
                table_name="monthly_active_users",
                qualified_name="analytics.monthly_active_users",
                asset_type="view",
                owner_id=owner.id,
                glossary_term_ids=[str(term.id)],
            )
            session.add(reg_asset)
            await session.commit()
            await session.refresh(reg_asset)
            created_ids["asset"] = reg_asset.id

        adapter = LocalRegistryAdapter(
            session_factory=session_factory,
            connection_manager=conn_mgr,
        )

        async def _cleanup() -> None:
            async with session_factory() as session:
                for key, model in (
                    ("asset", RegistryAsset),
                    ("term", RegistryGlossaryTerm),
                    ("owner", RegistryOwner),
                    ("ds", DataSource),
                ):
                    if key in created_ids:
                        obj = await session.get(model, created_ids[key])
                        if obj is not None:
                            await session.delete(obj)
                await session.commit()
            await conn_mgr.close_all()
            await engine.dispose()

        cleanup_cb = _cleanup

    try:
        async with adapter:
            results = await adapter.search_assets("monthly_active_users")
            assert len(results) >= 1
            mau = next(r for r in results if r.qualified_name == "analytics.monthly_active_users")
            assert isinstance(mau, MetadataAsset)
            assert mau.provider == provider_kind
            assert mau.provider_asset_id
            assert isinstance(mau.retrieved_at, datetime)
            assert isinstance(mau.raw, dict) and len(mau.raw) > 0
            assert len(mau.schema_fields) >= 2
            assert any(o.name == "Analytics Team" for o in mau.owners)
            assert any(t.name == "Active User" for t in mau.glossary_terms)
    finally:
        if cleanup_cb is not None:
            await cleanup_cb()
