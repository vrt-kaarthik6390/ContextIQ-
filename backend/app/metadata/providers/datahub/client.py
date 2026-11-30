"""Async GraphQL client for Acryl DataHub.

Status: implemented, fixture-tested, NOT live-tested (DataHub stack is omitted
locally to stay within WSL2 RAM constraints).
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.metadata.base.adapter import MetadataConnectionError

_RETRYABLE_STATUS_CODES = {429, 502, 503, 504}

_DATASET_FIELDS = """
urn
name
subTypes { typeNames }
properties { name description }
editableProperties { description }
ownership {
  owners {
    owner {
      ... on CorpUser { urn username properties { displayName email } }
      ... on CorpGroup { urn properties { displayName email } }
    }
  }
}
tags {
  tags {
    tag { urn name properties { name } }
  }
}
glossaryTerms {
  terms {
    term {
      urn
      properties { name description }
      parentNodes { nodes { ... on GlossaryNode { properties { name } } } }
    }
  }
}
domain {
  domain { urn properties { name } }
}
schemaMetadata {
  fields {
    fieldPath
    type
    nativeDataType
    nullable
    description
    globalTags {
      tags {
        tag { urn name properties { name } }
      }
    }
  }
}
"""

_QUERY_APP_CONFIG = """
query AppConfig {
  appConfig {
    appVersion
  }
}
"""

_QUERY_SEARCH_DATASETS = f"""
query SearchDatasets($query: String!, $start: Int!, $count: Int!) {{
  search(input: {{ type: DATASET, query: $query, start: $start, count: $count }}) {{
    total
    searchResults {{
      entity {{
        ... on Dataset {{
          {_DATASET_FIELDS}
        }}
      }}
    }}
  }}
}}
"""

_QUERY_GET_DATASET = f"""
query GetDataset($urn: String!) {{
  dataset(urn: $urn) {{
    {_DATASET_FIELDS}
  }}
}}
"""

_QUERY_SEARCH_GLOSSARY = """
query SearchGlossary($query: String!, $count: Int!) {
  search(input: { type: GLOSSARY_TERM, query: $query, start: 0, count: $count }) {
    searchResults {
      entity {
        ... on GlossaryTerm {
          urn
          properties { name description }
          parentNodes {
            nodes {
              ... on GlossaryNode {
                properties { name }
              }
            }
          }
        }
      }
    }
  }
}
"""

_QUERY_LINEAGE = f"""
query SearchLineage($urn: String!, $direction: LineageDirection!, $count: Int!) {{
  searchAcrossLineage(
    input: {{ urn: $urn, direction: $direction, start: 0, count: $count }}
  ) {{
    searchResults {{
      degree
      entity {{
        ... on Dataset {{
          {_DATASET_FIELDS}
        }}
      }}
    }}
  }}
}}
"""


class DataHubClient:
    """Async httpx GraphQL client for DataHub (`/api/graphql`).

    Implemented against DataHub's documented GraphQL schema; fixture-tested, NOT live-tested.
    """

    def __init__(
        self,
        base_url: str,
        token: str,
        timeout_seconds: float = 15.0,
        max_retries: int = 3,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        normalized = base_url.rstrip("/")
        graphql_url = normalized if normalized.endswith("/graphql") else f"{normalized}/api/graphql"
        self.graphql_url = graphql_url
        self._max_retries = max_retries
        self._client = httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            timeout=timeout_seconds,
            transport=transport,
        )

    async def execute_graphql(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a GraphQL query against DataHub with backoff retries."""
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._client.post(
                    self.graphql_url,
                    json={"query": query, "variables": variables or {}},
                )
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    await asyncio.sleep(0.25 * (2**attempt))
                    continue
                raise MetadataConnectionError(
                    f"DataHub request failed: {type(exc).__name__}"
                ) from exc

            if response.status_code in _RETRYABLE_STATUS_CODES and attempt < self._max_retries:
                await asyncio.sleep(0.25 * (2**attempt))
                continue

            if response.status_code in (401, 403):
                raise MetadataConnectionError(
                    f"DataHub authentication failed (HTTP {response.status_code})"
                )
            if response.status_code >= 400:
                raise MetadataConnectionError(f"DataHub API error HTTP {response.status_code}")

            body = response.json()
            if body.get("errors"):
                raise MetadataConnectionError(
                    f"DataHub GraphQL error: {body['errors'][0].get('message', 'unknown')}"
                )
            return dict(body.get("data") or {})

        raise MetadataConnectionError(f"DataHub request failed after retries: {last_exc}")

    async def get_app_config(self) -> dict[str, Any]:
        """Verify connectivity via DataHub `appConfig` query."""
        return await self.execute_graphql(_QUERY_APP_CONFIG)

    async def search_datasets(
        self,
        query: str,
        start: int = 0,
        count: int = 25,
    ) -> dict[str, Any]:
        """Search DATASET entities in DataHub."""
        return await self.execute_graphql(
            _QUERY_SEARCH_DATASETS,
            {"query": query or "*", "start": start, "count": count},
        )

    async def get_dataset(self, urn: str) -> dict[str, Any]:
        """Fetch a single Dataset by URN."""
        return await self.execute_graphql(_QUERY_GET_DATASET, {"urn": urn})

    async def search_glossary_terms(self, query: str = "*", count: int = 100) -> dict[str, Any]:
        """Search GLOSSARY_TERM entities in DataHub."""
        return await self.execute_graphql(
            _QUERY_SEARCH_GLOSSARY,
            {"query": query or "*", "count": count},
        )

    async def search_lineage(
        self,
        urn: str,
        direction: str,
        count: int = 50,
    ) -> dict[str, Any]:
        """Query UPSTREAM or DOWNSTREAM lineage via `searchAcrossLineage`."""
        return await self.execute_graphql(
            _QUERY_LINEAGE,
            {"urn": urn, "direction": direction, "count": count},
        )

    async def close(self) -> None:
        """Close the underlying httpx AsyncClient."""
        await self._client.aclose()
