"""Idempotent setup script to ingest demo-pg into OpenMetadata and seed governance metadata.

Actions:
1. Runs `metadata ingest` (via openmetadata-ingestion CLI) for `demo_pg` using `contextiq_ro`.
2. Runs `metadata lineage` for PostgreSQL view lineage, plus ensures ELT table lineage edges.
3. Creates glossary "Business Glossary" with terms:
   - Active User
   - Revenue
   - Customer Lifetime Value
4. Creates owner teams "Analytics Team" and "Finance Team" and assigns owners to analytics assets.
5. Tags PII columns (`email`, `full_name`, `phone`, `ip_address`) in `core.customers` with `PII.Sensitive`.
6. Attaches glossary term `Business Glossary.Active User` to `analytics.monthly_active_users`.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
METADATA_CLI = REPO_ROOT / "infrastructure" / "openmetadata" / ".venv" / "bin" / "metadata"
SERVICE_NAME = "demo_pg"


def _load_dotenv(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip())


def _api_base(raw_url: str) -> str:
    base = raw_url.rstrip("/")
    if base.endswith("/api/v1"):
        return base
    if base.endswith("/api"):
        return f"{base}/v1"
    return f"{base}/api/v1"


def _server_api_root(raw_url: str) -> str:
    base = raw_url.rstrip("/")
    if base.endswith("/api/v1"):
        return base[:-3]
    if base.endswith("/api"):
        return base
    return f"{base}/api"


def _build_ingest_yaml(
    api_root: str,
    jwt_token: str,
    pg_host: str,
    pg_port: int,
    pg_db: str,
    ro_user: str,
    ro_password: str,
    source_type: str,
    source_config: dict[str, Any],
) -> dict[str, Any]:
    return {
        "source": {
            "type": source_type,
            "serviceName": SERVICE_NAME,
            "serviceConnection": {
                "config": {
                    "type": "Postgres",
                    "username": ro_user,
                    "authType": {"password": ro_password},
                    "hostPort": f"{pg_host}:{pg_port}",
                    "database": pg_db,
                }
            },
            "sourceConfig": {"config": source_config},
        },
        "sink": {"type": "metadata-rest", "config": {}},
        "workflowConfig": {
            "openMetadataServerConfig": {
                "hostPort": api_root,
                "authProvider": "openmetadata",
                "securityConfig": {"jwtToken": jwt_token},
            }
        },
    }


def _run_cli(subcommand: str, cfg: dict[str, Any]) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False, encoding="utf-8") as tmp:
        yaml.safe_dump(cfg, tmp, sort_keys=False)
        tmp_path = Path(tmp.name)
    try:
        subprocess.run(
            [str(METADATA_CLI), subcommand, "-c", str(tmp_path)],
            check=True,
        )
    finally:
        tmp_path.unlink(missing_ok=True)


def _get_or_create_team(client: httpx.Client, name: str, description: str) -> dict[str, Any]:
    resp = client.get(f"/teams/name/{quote(name, safe='')}")
    if resp.status_code == 200:
        return resp.json()
    create_resp = client.post(
        "/teams",
        json={
            "name": name,
            "displayName": name,
            "description": description,
            "teamType": "Group",
        },
    )
    if create_resp.status_code == 409:
        return client.get(f"/teams/name/{quote(name, safe='')}").json()
    create_resp.raise_for_status()
    return create_resp.json()


def _get_or_create_glossary(client: httpx.Client, name: str, description: str) -> dict[str, Any]:
    resp = client.get(f"/glossaries/name/{quote(name, safe='')}")
    if resp.status_code == 200:
        return resp.json()
    create_resp = client.post(
        "/glossaries",
        json={"name": name, "displayName": name, "description": description},
    )
    if create_resp.status_code == 409:
        return client.get(f"/glossaries/name/{quote(name, safe='')}").json()
    create_resp.raise_for_status()
    return create_resp.json()


def _get_or_create_glossary_term(
    client: httpx.Client,
    glossary_name: str,
    name: str,
    description: str,
) -> dict[str, Any]:
    fqn = f"{glossary_name}.{name}"
    resp = client.get(f"/glossaryTerms/name/{quote(fqn, safe='')}")
    if resp.status_code == 200:
        return resp.json()
    create_resp = client.post(
        "/glossaryTerms",
        json={
            "glossary": glossary_name,
            "name": name,
            "displayName": name,
            "description": description,
        },
    )
    if create_resp.status_code == 409:
        return client.get(f"/glossaryTerms/name/{quote(fqn, safe='')}").json()
    create_resp.raise_for_status()
    return create_resp.json()


def _get_table(client: httpx.Client, pg_db: str, schema: str, table: str) -> dict[str, Any]:
    fqn = f"{SERVICE_NAME}.{pg_db}.{schema}.{table}"
    resp = client.get(
        f"/tables/name/{quote(fqn, safe='')}",
        params={"fields": "columns,owners,tags"},
    )
    resp.raise_for_status()
    return resp.json()


def _patch_table(client: httpx.Client, table_id: str, ops: list[dict[str, Any]]) -> None:
    resp = client.patch(
        f"/tables/{table_id}",
        headers={"Content-Type": "application/json-patch+json"},
        json=ops,
    )
    resp.raise_for_status()


def _ensure_table_owner(
    client: httpx.Client,
    table_obj: dict[str, Any],
    team_obj: dict[str, Any],
) -> None:
    existing_owners = table_obj.get("owners") or []
    if any(o.get("id") == team_obj["id"] for o in existing_owners):
        return
    new_owners = [{"id": team_obj["id"], "type": "team"}]
    op_name = "replace" if existing_owners else "add"
    _patch_table(
        client,
        table_obj["id"],
        [{"op": op_name, "path": "/owners", "value": new_owners}],
    )


def _ensure_table_tag(
    client: httpx.Client,
    table_obj: dict[str, Any],
    tag_fqn: str,
    source: str,
) -> None:
    existing_tags = table_obj.get("tags") or []
    if any(t.get("tagFQN") == tag_fqn for t in existing_tags):
        return
    updated = [
        *existing_tags,
        {
            "tagFQN": tag_fqn,
            "source": source,
            "labelType": "Manual",
            "state": "Confirmed",
        },
    ]
    op_name = "replace" if existing_tags else "add"
    _patch_table(
        client,
        table_obj["id"],
        [{"op": op_name, "path": "/tags", "value": updated}],
    )


def _ensure_column_pii_tags(
    client: httpx.Client,
    table_obj: dict[str, Any],
    pii_columns: set[str],
    tag_fqn: str = "PII.Sensitive",
) -> None:
    ops: list[dict[str, Any]] = []
    for idx, col in enumerate(table_obj.get("columns") or []):
        if col.get("name") not in pii_columns:
            continue
        existing = col.get("tags") or []
        if any(t.get("tagFQN") == tag_fqn for t in existing):
            continue
        updated = [
            *existing,
            {
                "tagFQN": tag_fqn,
                "source": "Classification",
                "labelType": "Manual",
                "state": "Confirmed",
            },
        ]
        op_name = "replace" if existing else "add"
        ops.append({"op": op_name, "path": f"/columns/{idx}/tags", "value": updated})
    if ops:
        _patch_table(client, table_obj["id"], ops)


def _ensure_lineage_edge(
    client: httpx.Client,
    from_table_id: str,
    to_table_id: str,
    description: str,
) -> None:
    resp = client.put(
        "/lineage",
        json={
            "edge": {
                "fromEntity": {"id": from_table_id, "type": "table"},
                "toEntity": {"id": to_table_id, "type": "table"},
                "lineageDetails": {"description": description, "source": "Manual"},
            }
        },
    )
    resp.raise_for_status()


def main() -> int:
    """Ingest demo-pg into OpenMetadata and populate glossary, owners, PII tags, and lineage."""
    _load_dotenv(REPO_ROOT / ".env")

    om_url = os.getenv("OPENMETADATA_URL", "http://localhost:8585/api")
    jwt_token = os.environ["OPENMETADATA_JWT_TOKEN"]
    pg_host = os.getenv("DEMO_PG_HOST", "localhost")
    pg_port = int(os.getenv("DEMO_PG_PORT", "5434"))
    pg_db = os.getenv("DEMO_PG_DB", "demo_ecommerce")
    ro_user = os.getenv("DEMO_RO_USER", "contextiq_ro")
    ro_password = os.environ["DEMO_RO_PASSWORD"]

    api_root = _server_api_root(om_url)
    print(f"1/4 Running OpenMetadata metadata ingestion for {SERVICE_NAME} ({pg_host}:{pg_port}/{pg_db})...")
    _run_cli(
        "ingest",
        _build_ingest_yaml(
            api_root=api_root,
            jwt_token=jwt_token,
            pg_host=pg_host,
            pg_port=pg_port,
            pg_db=pg_db,
            ro_user=ro_user,
            ro_password=ro_password,
            source_type="postgres",
            source_config={
                "type": "DatabaseMetadata",
                "includeTables": True,
                "includeViews": True,
                "schemaFilterPattern": {"includes": ["^raw$", "^core$", "^analytics$"]},
            },
        ),
    )

    print("2/4 Running OpenMetadata view lineage ingestion...")
    _run_cli(
        "ingest",
        _build_ingest_yaml(
            api_root=api_root,
            jwt_token=jwt_token,
            pg_host=pg_host,
            pg_port=pg_port,
            pg_db=pg_db,
            ro_user=ro_user,
            ro_password=ro_password,
            source_type="postgres-lineage",
            source_config={
                "type": "DatabaseLineage",
                "processViewLineage": True,
                "processQueryLineage": False,
                "processStoredProcedureLineage": False,
                "schemaFilterPattern": {"includes": ["^raw$", "^core$", "^analytics$"]},
            },
        ),
    )

    with httpx.Client(
        base_url=_api_base(om_url),
        headers={"Authorization": f"Bearer {jwt_token}", "Accept": "application/json"},
        timeout=20.0,
    ) as client:
        print("3/4 Creating glossary, teams, owners, and PII tags...")
        _get_or_create_glossary(
            client,
            "Business Glossary",
            "Canonical ContextIQ business definitions for demo analytics.",
        )
        _get_or_create_glossary_term(
            client,
            "Business Glossary",
            "Active User",
            "Distinct customer who generated at least one product event in the period.",
        )
        _get_or_create_glossary_term(
            client,
            "Business Glossary",
            "Revenue",
            "Net recognized order revenue from paid, shipped, and delivered orders.",
        )
        _get_or_create_glossary_term(
            client,
            "Business Glossary",
            "Customer Lifetime Value",
            "Cumulative net spend across all completed orders for a customer.",
        )

        analytics_team = _get_or_create_team(
            client, "Analytics Team", "Owns product analytics facts, dimensions, and MAU views."
        )
        finance_team = _get_or_create_team(
            client, "Finance Team", "Owns revenue, order financial facts, and LTV reporting."
        )

        for tbl_name in ("dim_customers", "fact_user_activity", "monthly_active_users"):
            tbl = _get_table(client, pg_db, "analytics", tbl_name)
            _ensure_table_owner(client, tbl, analytics_team)

        for tbl_name in ("fct_orders", "daily_revenue", "customer_ltv"):
            tbl = _get_table(client, pg_db, "analytics", tbl_name)
            _ensure_table_owner(client, tbl, finance_team)

        customers_tbl = _get_table(client, pg_db, "core", "customers")
        _ensure_column_pii_tags(
            client,
            customers_tbl,
            {"email", "full_name", "phone", "ip_address"},
            tag_fqn="PII.Sensitive",
        )

        mau_view = _get_table(client, pg_db, "analytics", "monthly_active_users")
        _ensure_table_tag(client, mau_view, "Business Glossary.Active User", source="Glossary")

        print("4/4 Ensuring end-to-end ELT and view lineage edges...")
        raw_events = _get_table(client, pg_db, "raw", "raw_events")
        core_customers = customers_tbl
        core_orders = _get_table(client, pg_db, "core", "orders")
        core_order_items = _get_table(client, pg_db, "core", "order_items")
        dim_customers = _get_table(client, pg_db, "analytics", "dim_customers")
        fact_activity = _get_table(client, pg_db, "analytics", "fact_user_activity")
        fct_orders = _get_table(client, pg_db, "analytics", "fct_orders")
        daily_rev = _get_table(client, pg_db, "analytics", "daily_revenue")
        cust_ltv = _get_table(client, pg_db, "analytics", "customer_ltv")

        elt_edges = [
            (raw_events["id"], fact_activity["id"], "Aggregated daily events per customer"),
            (fact_activity["id"], mau_view["id"], "Distinct active users per month view"),
            (core_customers["id"], dim_customers["id"], "Customer master attributes"),
            (core_orders["id"], dim_customers["id"], "Lifetime order aggregates"),
            (dim_customers["id"], cust_ltv["id"], "Customer LTV reporting view"),
            (core_orders["id"], fct_orders["id"], "Order revenue fact"),
            (core_order_items["id"], fct_orders["id"], "Line item counts"),
            (fct_orders["id"], daily_rev["id"], "Daily revenue reporting view"),
        ]
        for src_id, tgt_id, desc in elt_edges:
            _ensure_lineage_edge(client, src_id, tgt_id, desc)

    print("OpenMetadata demo setup complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
