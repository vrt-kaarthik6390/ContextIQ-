"""Hybrid MetadataAdapter trying MCP first and automatically falling back to native API."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Literal, TypeVar

import structlog

from app.mcp.exceptions import McpError
from app.metadata.base.adapter import (
    MetadataAdapter,
    MetadataConnectionError,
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

logger = structlog.get_logger("contextiq.metadata.fallback")
T = TypeVar("T")


def _mark_asset(asset: MetadataAsset, path: Literal["mcp", "native"], reason: str | None) -> None:
    asset.retrieval_path = path
    raw_extra = {"_retrieval_path": path}
    if reason:
        raw_extra["_fallback_reason"] = reason
    asset.raw = {**asset.raw, **raw_extra}


def _mark_lineage(graph: LineageGraph, path: Literal["mcp", "native"]) -> None:
    graph.retrieval_path = path
    for node in graph.nodes:
        _mark_asset(node, path, None)


class FallbackMetadataAdapter(MetadataAdapter):
    """Wraps primary (MCP) and fallback (native API) adapters with explicit provenance."""

    def __init__(self, primary: MetadataAdapter, fallback: MetadataAdapter) -> None:
        self.primary = primary
        self.fallback = fallback

    @property
    def provider_name(self) -> str:
        """Return canonical provider identifier."""
        return self.fallback.provider_name

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Combine capabilities across MCP and native fallback."""
        p = self.primary.capabilities
        f = self.fallback.capabilities
        return ProviderCapabilities(
            search=p.search or f.search,
            assets=p.assets or f.assets,
            schema=p.schema or f.schema,
            owners=p.owners or f.owners,
            glossary=p.glossary or f.glossary,
            lineage=p.lineage or f.lineage,
            column_lineage=p.column_lineage or f.column_lineage,
            quality=p.quality or f.quality,
            mcp_available=p.mcp_available,
        )

    async def _with_fallback(
        self,
        op_name: str,
        cap_flag: bool,
        primary_call: Callable[[], Awaitable[T]],
        fallback_call: Callable[[], Awaitable[T]],
        stamp: Callable[[T, Literal["mcp", "native"], str | None], None],
    ) -> T:
        reason: str | None = None
        if cap_flag:
            try:
                res = await primary_call()
                stamp(res, "mcp", None)
                return res
            except (UnsupportedOperation, MetadataConnectionError, McpError) as exc:
                reason = type(exc).__name__
                logger.warning(
                    "metadata_mcp_fallback_to_native",
                    provider=self.provider_name,
                    operation=op_name,
                    reason=reason,
                )
        else:
            reason = "UnsupportedByMcp"

        res = await fallback_call()
        stamp(res, "native", reason)
        return res

    async def test_connection(self) -> MetadataConnectionTestResult:
        """Test primary MCP connectivity and fall back to native API if MCP fails."""
        try:
            res = await self.primary.test_connection()
            return res.model_copy(update={"detail": "via mcp"})
        except (UnsupportedOperation, MetadataConnectionError, McpError) as exc:
            logger.warning(
                "metadata_mcp_test_fallback",
                provider=self.provider_name,
                reason=type(exc).__name__,
            )
            res = await self.fallback.test_connection()
            return res.model_copy(update={"detail": f"via native ({type(exc).__name__})"})

    async def search_assets(
        self,
        query: str,
        asset_type: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> list[MetadataAsset]:
        """Search assets via MCP, falling back to native REST/GraphQL on failure."""

        def _stamp_list(
            items: list[MetadataAsset],
            path: Literal["mcp", "native"],
            reason: str | None,
        ) -> None:
            for item in items:
                _mark_asset(item, path, reason)

        return await self._with_fallback(
            "search_assets",
            self.primary.capabilities.search,
            lambda: self.primary.search_assets(query, asset_type, limit, offset),
            lambda: self.fallback.search_assets(query, asset_type, limit, offset),
            _stamp_list,
        )

    async def get_asset(self, asset_id: str) -> MetadataAsset:
        """Fetch asset via MCP, falling back to native API on MCP failure/unavailability."""
        return await self._with_fallback(
            "get_asset",
            self.primary.capabilities.assets,
            lambda: self.primary.get_asset(asset_id),
            lambda: self.fallback.get_asset(asset_id),
            _mark_asset,
        )

    async def get_schema(self, asset_id: str) -> list[SchemaField]:
        """Fetch schema fields via MCP with automatic native fallback."""
        return await self._with_fallback(
            "get_schema",
            self.primary.capabilities.schema,
            lambda: self.primary.get_schema(asset_id),
            lambda: self.fallback.get_schema(asset_id),
            lambda _res, _p, _r: None,
        )

    async def get_owners(self, asset_id: str) -> list[Owner]:
        """Fetch asset owners via MCP with automatic native fallback."""
        return await self._with_fallback(
            "get_owners",
            self.primary.capabilities.owners,
            lambda: self.primary.get_owners(asset_id),
            lambda: self.fallback.get_owners(asset_id),
            lambda _res, _p, _r: None,
        )

    async def get_glossary_terms(self, query: str | None = None) -> list[GlossaryTerm]:
        """Fetch glossary terms via MCP with automatic native fallback."""

        def _stamp_terms(
            items: list[GlossaryTerm],
            path: Literal["mcp", "native"],
            reason: str | None,
        ) -> None:
            for item in items:
                extra = {"_retrieval_path": path}
                if reason:
                    extra["_fallback_reason"] = reason
                item.raw = {**item.raw, **extra}

        return await self._with_fallback(
            "get_glossary_terms",
            self.primary.capabilities.glossary,
            lambda: self.primary.get_glossary_terms(query),
            lambda: self.fallback.get_glossary_terms(query),
            _stamp_terms,
        )

    async def get_lineage(self, asset_id: str, depth: int = 2) -> LineageGraph:
        """Fetch lineage graph via MCP with automatic native fallback."""
        return await self._with_fallback(
            "get_lineage",
            self.primary.capabilities.lineage,
            lambda: self.primary.get_lineage(asset_id, depth),
            lambda: self.fallback.get_lineage(asset_id, depth),
            lambda graph, path, _reason: _mark_lineage(graph, path),
        )

    async def get_quality_status(self, asset_id: str) -> QualityStatus:
        """Fetch quality status via MCP when supported, else native REST API."""

        def _stamp_q(
            q: QualityStatus,
            path: Literal["mcp", "native"],
            reason: str | None,
        ) -> None:
            extra = {"_retrieval_path": path}
            if reason:
                extra["_fallback_reason"] = reason
            q.raw = {**q.raw, **extra}

        return await self._with_fallback(
            "get_quality_status",
            self.primary.capabilities.quality,
            lambda: self.primary.get_quality_status(asset_id),
            lambda: self.fallback.get_quality_status(asset_id),
            _stamp_q,
        )

    async def close(self) -> None:
        """Close both primary and fallback adapters."""
        await self.primary.close()
        await self.fallback.close()
