"""LocalRegistryAdapter implementing MetadataAdapter for the no-catalog path."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database.connection.manager import ConnectionManager
from app.database.connection.models import DataSource
from app.database.discovery.scanner import ScanResult, SchemaScanner
from app.metadata.base.adapter import (
    AssetNotFoundError,
    MetadataAdapter,
    UnsupportedOperation,
)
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
from app.metadata.normalization.asset_normalizer import normalize_qualified_name
from app.metadata.registry.glossary import GlossaryService
from app.metadata.registry.models import (
    RegistryAsset,
    RegistryGlossaryTerm,
    RegistryOwner,
)


class LocalRegistryAdapter(MetadataAdapter):
    """MetadataAdapter combining Phase 1 DB discovery with local ContextIQ registry tables."""

    _CAPABILITIES = ProviderCapabilities(
        search=True,
        assets=True,
        schema=True,
        owners=True,
        glossary=True,
        lineage=False,
        column_lineage=False,
        quality=False,
        mcp_available=False,
    )

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        connection_manager: ConnectionManager,
        scan_cache: dict[UUID, ScanResult] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._connection_manager = connection_manager
        self._scan_cache = scan_cache if scan_cache is not None else {}
        self._glossary_service = GlossaryService()

    @property
    def provider_name(self) -> str:
        """Return canonical provider identifier for the local registry."""
        return "local_registry"

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Declare supported capabilities for the local registry."""
        return self._CAPABILITIES

    async def test_connection(self) -> MetadataConnectionTestResult:
        """Verify ContextIQ PostgreSQL registry tables are reachable."""
        start = time.perf_counter()
        async with self._session_factory() as session:
            await session.execute(text("SELECT 1"))
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return MetadataConnectionTestResult(
            ok=True,
            provider=self.provider_name,
            latency_ms=latency_ms,
            version="local-registry-v1",
        )

    async def _load_all_assets(self) -> list[MetadataAsset]:
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            data_sources = list(
                (
                    await session.scalars(
                        select(DataSource)
                        .where(DataSource.is_active.is_(True))
                        .order_by(DataSource.created_at)
                    )
                ).all()
            )
            reg_assets = list((await session.scalars(select(RegistryAsset))).all())
            reg_owners = list((await session.scalars(select(RegistryOwner))).all())
            reg_terms = list((await session.scalars(select(RegistryGlossaryTerm))).all())

        owners_by_id: dict[UUID, Owner] = {
            o.id: Owner(
                id=str(o.id),
                name=o.name,
                display_name=o.display_name,
                type="user" if o.owner_type == "user" else "team",
                email=o.email,
            )
            for o in reg_owners
        }
        terms_by_id: dict[str, GlossaryTerm] = {
            str(t.id): GlossaryTerm(
                id=str(t.id),
                name=t.name,
                fully_qualified_name=f"{t.glossary_name}.{t.name}",
                glossary_name=t.glossary_name,
                description=t.description,
                synonyms=list(t.synonyms or []),
                provider=self.provider_name,
                provider_asset_id=str(t.id),
                retrieved_at=now,
                raw={"id": str(t.id), "name": t.name, "glossary_name": t.glossary_name},
            )
            for t in reg_terms
        }

        table_ann: dict[tuple[UUID, str, str], RegistryAsset] = {}
        col_ann: dict[tuple[UUID, str, str, str], RegistryAsset] = {}
        for ra in reg_assets:
            if ra.column_name:
                col_ann[(ra.data_source_id, ra.schema_name, ra.table_name, ra.column_name)] = ra
            else:
                table_ann[(ra.data_source_id, ra.schema_name, ra.table_name)] = ra

        scanner = SchemaScanner()
        results: list[MetadataAsset] = []
        for ds in data_sources:
            scan = self._scan_cache.get(ds.id)
            if scan is None:
                adapter = await self._connection_manager.get_adapter(ds)
                scan = await scanner.scan(adapter=adapter, data_source_id=ds.id)
                self._scan_cache[ds.id] = scan

            for tbl in scan.tables:
                t_reg = table_ann.get((ds.id, tbl.schema_name, tbl.table_name))
                fields: list[SchemaField] = []
                for col in tbl.columns:
                    c_reg = col_ann.get((ds.id, tbl.schema_name, tbl.table_name, col.name))
                    fields.append(
                        SchemaField(
                            name=col.name,
                            data_type=col.data_type,
                            normalized_type=col.normalized_type,
                            nullable=col.nullable,
                            description=(
                                c_reg.description
                                if c_reg and c_reg.description
                                else col.description
                            ),
                            tags=list(c_reg.tags) if c_reg else [],
                            ordinal=col.ordinal,
                        )
                    )

                owners: list[Owner] = []
                if t_reg and t_reg.owner_id and t_reg.owner_id in owners_by_id:
                    owners.append(owners_by_id[t_reg.owner_id])

                terms: list[GlossaryTerm] = []
                if t_reg:
                    for tid in t_reg.glossary_term_ids or []:
                        if str(tid) in terms_by_id:
                            terms.append(terms_by_id[str(tid)])

                provider_asset_id = f"{ds.id}:{tbl.schema_name}.{tbl.table_name}"
                results.append(
                    MetadataAsset(
                        id=f"local_registry:{provider_asset_id}",
                        provider=self.provider_name,
                        provider_asset_id=provider_asset_id,
                        type=tbl.kind,
                        name=tbl.table_name,
                        qualified_name=normalize_qualified_name(
                            f"{tbl.schema_name}.{tbl.table_name}"
                        ),
                        description=(
                            t_reg.description if t_reg and t_reg.description else tbl.description
                        ),
                        tags=list(t_reg.tags) if t_reg else [],
                        domain=(t_reg.domain if t_reg and t_reg.domain else tbl.schema_name),
                        owners=owners,
                        glossary_terms=terms,
                        schema_fields=fields,
                        retrieved_at=now,
                        raw={
                            "data_source_id": str(ds.id),
                            "data_source_name": ds.name,
                            "dialect": ds.dialect,
                            "table": tbl.model_dump(mode="json"),
                        },
                    )
                )
        return results

    async def search_assets(
        self,
        query: str,
        asset_type: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> list[MetadataAsset]:
        """Search tables and views across registered data sources and local annotations."""
        all_assets = await self._load_all_assets()
        needle = query.strip().lower()
        filtered: list[MetadataAsset] = []
        for asset in all_assets:
            if asset_type and asset.type != asset_type:
                continue
            if needle in ("", "*"):
                filtered.append(asset)
                continue
            haystack = " ".join(
                [
                    asset.name,
                    asset.qualified_name,
                    asset.description or "",
                    " ".join(asset.tags),
                    " ".join(f.name for f in asset.schema_fields),
                ]
            ).lower()
            if needle in haystack:
                filtered.append(asset)

        return filtered[offset : offset + limit]

    async def get_asset(self, asset_id: str) -> MetadataAsset:
        """Fetch an asset by local_registry ID, `<ds_id>:<schema>.<table>`, or canonical FQN."""
        cleaned = asset_id.removeprefix("local_registry:")
        norm_target = normalize_qualified_name(cleaned.split(":", 1)[-1])
        all_assets = await self._load_all_assets()
        for asset in all_assets:
            if asset.provider_asset_id == cleaned or asset.id == asset_id:
                return asset
        for asset in all_assets:
            if asset.qualified_name == norm_target:
                return asset
        raise AssetNotFoundError(f"Asset '{asset_id}' not found in local_registry")

    async def get_schema(self, asset_id: str) -> list[SchemaField]:
        """Return normalized schema fields for a local registry asset."""
        return (await self.get_asset(asset_id)).schema_fields

    async def get_owners(self, asset_id: str) -> list[Owner]:
        """Return local registry owners for an asset."""
        return (await self.get_asset(asset_id)).owners

    async def get_glossary_terms(self, query: str | None = None) -> list[GlossaryTerm]:
        """List or search glossary terms from the local registry."""
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            rows = await self._glossary_service.list_terms(session, query=query)
        return [
            GlossaryTerm(
                id=str(t.id),
                name=t.name,
                fully_qualified_name=f"{t.glossary_name}.{t.name}",
                glossary_name=t.glossary_name,
                description=t.description,
                synonyms=list(t.synonyms or []),
                provider=self.provider_name,
                provider_asset_id=str(t.id),
                retrieved_at=now,
                raw={"id": str(t.id), "name": t.name, "glossary_name": t.glossary_name},
            )
            for t in rows
        ]

    async def get_lineage(self, asset_id: str, depth: int = 2) -> LineageGraph:
        """Raise UnsupportedOperation because local_registry has no lineage engine."""
        raise UnsupportedOperation("Provider 'local_registry' does not support 'get_lineage'")

    async def get_quality_status(self, asset_id: str) -> QualityStatus:
        """Raise UnsupportedOperation because local_registry has no quality runner."""
        raise UnsupportedOperation(
            "Provider 'local_registry' does not support 'get_quality_status'"
        )
