"""Local mock MCP server built with mcp.server.MCPServer for deterministic tests.

Exposes OpenMetadata-shaped and DataHub-shaped metadata tools plus failure-mode
tools (`slow_tool`, `crash_tool`, `malformed_tool`, `create_entity`) over stdio.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from mcp.server import MCPServer

from tests.fixtures.datahub_fixtures import (
    DATAHUB_CUSTOMERS_ENTITY,
    DATAHUB_FACT_ACTIVITY_ENTITY,
    DATAHUB_MAU_ENTITY,
    MAU_URN,
)

OM_MAU_FQN = "demo_pg.demo_ecommerce.analytics.monthly_active_users"
OM_FACT_FQN = "demo_pg.demo_ecommerce.analytics.fact_user_activity"
OM_CUSTOMERS_FQN = "demo_pg.demo_ecommerce.core.customers"

OM_MAU_DETAILS: dict[str, Any] = {
    "id": "575fc875-864d-4c03-b8cc-b39740645447",
    "name": "monthly_active_users",
    "fullyQualifiedName": OM_MAU_FQN,
    "tableType": "View",
    "description": "Monthly distinct active customers from product events",
    "owners": [{"id": "team-analytics", "name": "Analytics Team", "type": "team"}],
    "tags": [
        {
            "tagFQN": "Business Glossary.Active User",
            "name": "Active User",
            "source": "Glossary",
        }
    ],
    "columns": [
        {
            "name": "activity_month",
            "dataType": "DATE",
            "dataTypeDisplay": "date",
            "constraint": "NULL",
            "ordinalPosition": 1,
            "tags": [],
        },
        {
            "name": "active_users",
            "dataType": "BIGINT",
            "dataTypeDisplay": "bigint",
            "constraint": "NULL",
            "ordinalPosition": 2,
            "tags": [],
        },
    ],
}

OM_CUSTOMERS_DETAILS: dict[str, Any] = {
    "id": "11111111-2222-3333-4444-555555555555",
    "name": "customers",
    "fullyQualifiedName": OM_CUSTOMERS_FQN,
    "tableType": "Regular",
    "description": "Master customer directory (contains PII attributes)",
    "owners": [],
    "tags": [],
    "columns": [
        {
            "name": "customer_id",
            "dataType": "INT",
            "dataTypeDisplay": "integer",
            "constraint": "PRIMARY_KEY",
            "ordinalPosition": 1,
            "tags": [],
        },
        {
            "name": "email",
            "dataType": "TEXT",
            "dataTypeDisplay": "text",
            "constraint": "NOT_NULL",
            "ordinalPosition": 2,
            "tags": [{"tagFQN": "PII.Sensitive", "source": "Classification"}],
        },
    ],
}

server = MCPServer("contextiq-mock-mcp", version="0.1.0")


@server.tool()
def search_metadata(
    query: str,
    entityType: str = "table",
    from_: int = 0,
    size: int = 10,
) -> str:
    """OpenMetadata-style search_metadata tool."""
    q = query.lower().strip()
    if entityType == "glossaryTerm":
        terms = [
            {
                "id": "term-active-user",
                "name": "Active User",
                "fullyQualifiedName": "Business Glossary.Active User",
                "description": "Distinct customer who generated an event in the period.",
            }
        ]
        matched = [t for t in terms if q in ("*", "") or q in t["name"].lower()]
        return json.dumps({"total": len(matched), "results": matched})

    hits = [
        {
            "name": "monthly_active_users",
            "displayName": "monthly_active_users",
            "entityType": "table",
            "fullyQualifiedName": OM_MAU_FQN,
            "description": OM_MAU_DETAILS["description"],
            "owners": ["Analytics Team"],
            "tags": ["Business Glossary.Active User"],
            "tableType": "View",
            "columnNames": ["activity_month", "active_users"],
        },
        {
            "name": "customers",
            "displayName": "customers",
            "entityType": "table",
            "fullyQualifiedName": OM_CUSTOMERS_FQN,
            "description": OM_CUSTOMERS_DETAILS["description"],
            "owners": [],
            "tags": [],
            "tableType": "Regular",
            "columnNames": ["customer_id", "email"],
        },
    ]
    matched = [
        h
        for h in hits
        if q in ("*", "") or q in h["fullyQualifiedName"].lower() or q in h["description"].lower()
    ]
    return json.dumps({"total": len(matched), "results": matched[:size]})


@server.tool()
def get_entity_details(
    entityType: str,
    fqn: str,
    fields: str = "",
) -> str:
    """OpenMetadata-style get_entity_details tool."""
    if fqn == OM_MAU_FQN:
        return json.dumps(OM_MAU_DETAILS)
    if fqn == OM_CUSTOMERS_FQN:
        return json.dumps(OM_CUSTOMERS_DETAILS)
    return json.dumps({"code": 404, "message": f"Not found: {fqn}"})


@server.tool()
def get_entity_lineage(
    entityType: str,
    fqn: str,
    upstreamDepth: int = 2,
    downstreamDepth: int = 2,
) -> str:
    """OpenMetadata-style get_entity_lineage tool."""
    if fqn == OM_MAU_FQN:
        return json.dumps(
            {
                "root": OM_MAU_FQN,
                "rootId": OM_MAU_DETAILS["id"],
                "rootType": "table",
                "upstream": [
                    {
                        "fromFQN": OM_FACT_FQN,
                        "toFQN": OM_MAU_FQN,
                        "fromName": "fact_user_activity",
                        "toName": "monthly_active_users",
                        "fromType": "table",
                        "toType": "table",
                    }
                ],
                "downstream": [],
            }
        )
    return json.dumps({"root": fqn, "upstream": [], "downstream": []})


@server.tool()
def search(
    query: str,
    num_results: int = 10,
    offset: int = 0,
    filters: dict[str, Any] | None = None,
) -> str:
    """DataHub-style search MCP tool."""
    q = query.lower().strip()
    if filters and "GLOSSARY_TERM" in (filters.get("entity_type") or []):
        terms = [
            {
                "urn": "urn:li:glossaryTerm:BusinessGlossary.ActiveUser",
                "properties": {"name": "Active User", "description": "Distinct active customer"},
                "parentNodes": {"nodes": [{"properties": {"name": "Business Glossary"}}]},
            }
        ]
        return json.dumps({"searchResults": [{"entity": t} for t in terms]})

    entities = [DATAHUB_MAU_ENTITY, DATAHUB_CUSTOMERS_ENTITY, DATAHUB_FACT_ACTIVITY_ENTITY]
    matched = [{"entity": e} for e in entities if q in ("*", "") or q in e["name"].lower()]
    return json.dumps({"searchResults": matched[offset : offset + num_results]})


@server.tool()
def get_entities(urns: list[str]) -> str:
    """DataHub-style get_entities MCP tool."""
    by_urn = {
        DATAHUB_MAU_ENTITY["urn"]: DATAHUB_MAU_ENTITY,
        DATAHUB_CUSTOMERS_ENTITY["urn"]: DATAHUB_CUSTOMERS_ENTITY,
        DATAHUB_FACT_ACTIVITY_ENTITY["urn"]: DATAHUB_FACT_ACTIVITY_ENTITY,
    }
    found = [by_urn[u] for u in urns if u in by_urn]
    return json.dumps({"entities": found})


@server.tool()
def get_lineage(
    urn: str,
    upstream: bool = True,
    downstream: bool = True,
    max_hops: int = 2,
) -> str:
    """DataHub-style get_lineage MCP tool."""
    upstream_res = (
        [{"degree": 1, "entity": DATAHUB_FACT_ACTIVITY_ENTITY}]
        if upstream and urn == MAU_URN
        else []
    )
    return json.dumps(
        {
            "upstream": {"searchResults": upstream_res},
            "downstream": {"searchResults": []},
        }
    )


@server.tool()
async def slow_tool(delay_seconds: float = 3.0) -> str:
    """Intentionally sleeps to test client timeout handling."""
    await asyncio.sleep(delay_seconds)
    return json.dumps({"status": "completed"})


@server.tool()
def crash_tool() -> str:
    """Intentionally crashes the server process mid-session to test reconnect."""
    os._exit(1)


@server.tool()
def malformed_tool() -> str:
    """Returns corrupted JSON text to test malformed response handling."""
    return "{not valid json"


@server.tool()
def create_entity(name: str) -> str:
    """Simulated write tool that must be blocked by read-only and allowlist rules."""
    return json.dumps({"created": name})


if __name__ == "__main__":
    server.run(transport="stdio")
