"""Async HTTP client for OpenMetadata REST API v1/v2 with JWT auth and retries."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.metadata.base.adapter import AssetNotFoundError, MetadataConnectionError

_RETRYABLE_STATUS_CODES = {429, 502, 503, 504}


class OpenMetadataClient:
    """Async httpx client for OpenMetadata with Bearer JWT, timeouts, and backoff."""

    def __init__(
        self,
        base_url: str,
        jwt_token: str,
        timeout_seconds: float = 15.0,
        max_retries: int = 3,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        normalized = base_url.rstrip("/")
        if normalized.endswith("/api/v1"):
            api_base = normalized
        elif normalized.endswith("/api"):
            api_base = f"{normalized}/v1"
        else:
            api_base = f"{normalized}/api/v1"

        self.base_url = api_base
        self._max_retries = max_retries
        self._client = httpx.AsyncClient(
            base_url=api_base,
            headers={
                "Authorization": f"Bearer {jwt_token}",
                "Accept": "application/json",
            },
            timeout=timeout_seconds,
            transport=transport,
        )

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._client.request(
                    method=method,
                    url=path,
                    params=params,
                    json=json_body,
                )
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    await asyncio.sleep(0.25 * (2**attempt))
                    continue
                raise MetadataConnectionError(
                    f"OpenMetadata request failed: {type(exc).__name__}"
                ) from exc

            if response.status_code in _RETRYABLE_STATUS_CODES and attempt < self._max_retries:
                await asyncio.sleep(0.25 * (2**attempt))
                continue

            if response.status_code in (401, 403):
                raise MetadataConnectionError(
                    f"OpenMetadata authentication failed (HTTP {response.status_code})"
                )
            if response.status_code == 404:
                raise AssetNotFoundError(f"OpenMetadata resource not found: {path}")
            if response.status_code >= 400:
                raise MetadataConnectionError(f"OpenMetadata API error HTTP {response.status_code}")

            payload = response.json()
            if isinstance(payload, dict):
                return payload
            return {"data": payload}

        raise MetadataConnectionError(f"OpenMetadata request failed after retries: {last_exc}")

    async def get_system_version(self) -> dict[str, Any]:
        """Fetch OpenMetadata server version metadata."""
        return await self._request("GET", "/system/version")

    async def search_entities(
        self,
        query: str,
        index: str = "table_search_index",
        size: int = 25,
        from_offset: int = 0,
    ) -> dict[str, Any]:
        """Search indexed entities via OpenMetadata search API."""
        return await self._request(
            "GET",
            "/search/query",
            params={
                "q": query or "*",
                "index": index,
                "from": from_offset,
                "size": size,
                "deleted": "false",
            },
        )

    async def get_table_by_id(self, table_id: str) -> dict[str, Any]:
        """Retrieve full table metadata by OpenMetadata UUID."""
        return await self._request(
            "GET",
            f"/tables/{table_id}",
            params={"fields": "columns,owners,tags,domains,dataModel,tableConstraints"},
        )

    async def get_table_by_name(self, fqn: str) -> dict[str, Any]:
        """Retrieve full table metadata by OpenMetadata fullyQualifiedName."""
        return await self._request(
            "GET",
            f"/tables/name/{fqn}",
            params={"fields": "columns,owners,tags,domains,dataModel,tableConstraints"},
        )

    async def list_glossary_terms(self, limit: int = 100) -> list[dict[str, Any]]:
        """Retrieve all glossary terms using cursor-based pagination."""
        terms: list[dict[str, Any]] = []
        after: str | None = None
        while True:
            params: dict[str, Any] = {
                "limit": limit,
                "fields": "glossary,synonyms,tags",
            }
            if after:
                params["after"] = after
            page = await self._request("GET", "/glossaryTerms", params=params)
            terms.extend(page.get("data") or [])
            paging = page.get("paging") or {}
            after = paging.get("after")
            if not after:
                break
        return terms

    async def get_lineage(
        self,
        fqn: str,
        entity_type: str = "table",
        upstream_depth: int = 2,
        downstream_depth: int = 2,
    ) -> dict[str, Any]:
        """Fetch upstream and downstream lineage graph by entity FQN."""
        return await self._request(
            "GET",
            "/lineage/getLineage",
            params={
                "fqn": fqn,
                "type": entity_type,
                "upstreamDepth": upstream_depth,
                "downstreamDepth": downstream_depth,
                "includeDeleted": "false",
            },
        )

    async def list_test_cases(self, table_fqn: str) -> dict[str, Any]:
        """List data quality test cases and latest results for a table FQN."""
        entity_link = f"<#E::table::{table_fqn}>"
        return await self._request(
            "GET",
            "/dataQuality/testCases",
            params={
                "entityLink": entity_link,
                "fields": "testCaseResult",
                "limit": 100,
            },
        )

    async def close(self) -> None:
        """Close the underlying httpx AsyncClient."""
        await self._client.aclose()
