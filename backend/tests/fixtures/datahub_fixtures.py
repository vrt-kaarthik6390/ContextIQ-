"""Recorded DataHub GraphQL fixtures and MockTransport helper for fixture testing."""

from __future__ import annotations

import json
from typing import Any

import httpx

MAU_URN = (
    "urn:li:dataset:(urn:li:dataPlatform:postgres,"
    "demo_ecommerce.analytics.monthly_active_users,PROD)"
)
FACT_ACTIVITY_URN = (
    "urn:li:dataset:(urn:li:dataPlatform:postgres,demo_ecommerce.analytics.fact_user_activity,PROD)"
)
CUSTOMERS_URN = "urn:li:dataset:(urn:li:dataPlatform:postgres,demo_ecommerce.core.customers,PROD)"

ACTIVE_USER_TERM_URN = "urn:li:glossaryTerm:BusinessGlossary.ActiveUser"

DATAHUB_MAU_ENTITY: dict[str, Any] = {
    "urn": MAU_URN,
    "name": "demo_ecommerce.analytics.monthly_active_users",
    "subTypes": {"typeNames": ["View"]},
    "properties": {
        "name": "demo_ecommerce.analytics.monthly_active_users",
        "description": "Monthly distinct active customers from product events",
    },
    "editableProperties": {"description": None},
    "ownership": {
        "owners": [
            {
                "owner": {
                    "urn": "urn:li:corpGroup:analytics-team",
                    "properties": {
                        "displayName": "Analytics Team",
                        "email": "analytics@example.com",
                    },
                }
            }
        ]
    },
    "tags": {"tags": []},
    "glossaryTerms": {
        "terms": [
            {
                "term": {
                    "urn": ACTIVE_USER_TERM_URN,
                    "properties": {
                        "name": "Active User",
                        "description": "Distinct customer who generated an event in the period.",
                    },
                    "parentNodes": {"nodes": [{"properties": {"name": "Business Glossary"}}]},
                }
            }
        ]
    },
    "domain": {"domain": {"urn": "urn:li:domain:analytics", "properties": {"name": "analytics"}}},
    "schemaMetadata": {
        "fields": [
            {
                "fieldPath": "activity_month",
                "type": "DATE",
                "nativeDataType": "date",
                "nullable": True,
                "description": "Month bucket",
                "globalTags": {"tags": []},
            },
            {
                "fieldPath": "active_users",
                "type": "NUMBER",
                "nativeDataType": "bigint",
                "nullable": True,
                "description": "Distinct active customers",
                "globalTags": {"tags": []},
            },
        ]
    },
}

DATAHUB_CUSTOMERS_ENTITY: dict[str, Any] = {
    "urn": CUSTOMERS_URN,
    "name": "demo_ecommerce.core.customers",
    "subTypes": {"typeNames": ["Table"]},
    "properties": {
        "name": "demo_ecommerce.core.customers",
        "description": "Master customer directory (contains PII attributes)",
    },
    "editableProperties": {"description": None},
    "ownership": {"owners": []},
    "tags": {"tags": []},
    "glossaryTerms": {"terms": []},
    "domain": {"domain": {"urn": "urn:li:domain:core", "properties": {"name": "core"}}},
    "schemaMetadata": {
        "fields": [
            {
                "fieldPath": "customer_id",
                "type": "NUMBER",
                "nativeDataType": "integer",
                "nullable": False,
                "description": "Primary key",
                "globalTags": {"tags": []},
            },
            {
                "fieldPath": "email",
                "type": "STRING",
                "nativeDataType": "text",
                "nullable": False,
                "description": "Customer primary email address (PII)",
                "globalTags": {
                    "tags": [
                        {
                            "tag": {
                                "urn": "urn:li:tag:PII.Sensitive",
                                "name": "PII.Sensitive",
                                "properties": {"name": "PII.Sensitive"},
                            }
                        }
                    ]
                },
            },
            {
                "fieldPath": "full_name",
                "type": "STRING",
                "nativeDataType": "text",
                "nullable": False,
                "description": "Customer full name (PII)",
                "globalTags": {
                    "tags": [
                        {
                            "tag": {
                                "urn": "urn:li:tag:PII.Sensitive",
                                "name": "PII.Sensitive",
                                "properties": {"name": "PII.Sensitive"},
                            }
                        }
                    ]
                },
            },
        ]
    },
}

DATAHUB_FACT_ACTIVITY_ENTITY: dict[str, Any] = {
    "urn": FACT_ACTIVITY_URN,
    "name": "demo_ecommerce.analytics.fact_user_activity",
    "subTypes": {"typeNames": ["Table"]},
    "properties": {"name": "demo_ecommerce.analytics.fact_user_activity", "description": None},
    "editableProperties": {"description": None},
    "ownership": {
        "owners": [
            {
                "owner": {
                    "urn": "urn:li:corpGroup:analytics-team",
                    "properties": {"displayName": "Analytics Team", "email": None},
                }
            }
        ]
    },
    "tags": {"tags": []},
    "glossaryTerms": {"terms": []},
    "domain": None,
    "schemaMetadata": {"fields": []},
}


def build_datahub_mock_transport() -> httpx.MockTransport:
    """Return an httpx.MockTransport serving recorded DataHub GraphQL fixture responses."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        query = body.get("query", "")
        variables = body.get("variables") or {}

        if "appConfig" in query:
            return httpx.Response(200, json={"data": {"appConfig": {"appVersion": "0.14.1"}}})

        if "SearchGlossary" in query:
            needle = str(variables.get("query", "*")).lower()
            terms = [
                {
                    "entity": {
                        "urn": ACTIVE_USER_TERM_URN,
                        "properties": {
                            "name": "Active User",
                            "description": (
                                "Distinct customer who generated an event in the period."
                            ),
                        },
                        "parentNodes": {"nodes": [{"properties": {"name": "Business Glossary"}}]},
                    }
                },
                {
                    "entity": {
                        "urn": "urn:li:glossaryTerm:BusinessGlossary.Revenue",
                        "properties": {"name": "Revenue", "description": "Net recognized revenue."},
                        "parentNodes": {"nodes": [{"properties": {"name": "Business Glossary"}}]},
                    }
                },
            ]
            if needle not in ("*", ""):
                terms = [
                    t
                    for t in terms
                    if needle in t["entity"]["properties"]["name"].lower()
                ]
            return httpx.Response(200, json={"data": {"search": {"searchResults": terms}}})

        if "SearchLineage" in query:
            direction = variables.get("direction")
            urn = variables.get("urn")
            if direction == "UPSTREAM" and urn == MAU_URN:
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "searchAcrossLineage": {
                                "searchResults": [
                                    {"degree": 1, "entity": DATAHUB_FACT_ACTIVITY_ENTITY}
                                ]
                            }
                        }
                    },
                )
            return httpx.Response(
                200,
                json={"data": {"searchAcrossLineage": {"searchResults": []}}},
            )

        if "GetDataset" in query:
            urn = variables.get("urn")
            mapping = {
                MAU_URN: DATAHUB_MAU_ENTITY,
                CUSTOMERS_URN: DATAHUB_CUSTOMERS_ENTITY,
                FACT_ACTIVITY_URN: DATAHUB_FACT_ACTIVITY_ENTITY,
            }
            return httpx.Response(200, json={"data": {"dataset": mapping.get(urn)}})

        if "SearchDatasets" in query:
            q = str(variables.get("query", "*")).lower()
            all_entities = [
                DATAHUB_MAU_ENTITY,
                DATAHUB_CUSTOMERS_ENTITY,
                DATAHUB_FACT_ACTIVITY_ENTITY,
            ]
            matched = [
                {"entity": e}
                for e in all_entities
                if q in ("*", "")
                or q in e["name"].lower()
                or q in (e["properties"]["description"] or "").lower()
            ]
            return httpx.Response(
                200,
                json={"data": {"search": {"total": len(matched), "searchResults": matched}}},
            )

        return httpx.Response(400, json={"errors": [{"message": "Unhandled mock GraphQL query"}]})

    return httpx.MockTransport(handler)
