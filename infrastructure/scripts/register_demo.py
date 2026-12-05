"""Register demo PostgreSQL and MySQL read-only connections via the ContextIQ API."""

from __future__ import annotations

import os
import sys

import httpx


def _ensure_source(client: httpx.Client, existing_names: set[str], payload: dict[str, object]) -> None:
    name = str(payload["name"])
    if name in existing_names:
        print(f"Data source '{name}' already registered; skipping.")
        return

    resp = client.post("/api/v1/data-sources", json=payload)
    resp.raise_for_status()
    created = resp.json()
    ds_id = created["id"]
    print(f"Registered '{name}' (id={ds_id}, dialect={created['dialect']})")

    test_resp = client.post(f"/api/v1/data-sources/{ds_id}/test")
    test_resp.raise_for_status()
    test_data = test_resp.json()
    print(f"  Connectivity test ok={test_data['ok']} latency_ms={test_data['latency_ms']}")


def main() -> int:
    """Register both demo databases through /api/v1/data-sources."""
    api_url = os.getenv("CONTEXTIQ_API_URL", "http://127.0.0.1:8000").rstrip("/")
    ro_user = os.getenv("DEMO_RO_USER", "contextiq_ro")
    ro_password = os.environ["DEMO_RO_PASSWORD"]

    pg_payload: dict[str, object] = {
        "name": "demo-postgres",
        "dialect": "postgres",
        "host": os.getenv("DEMO_PG_HOST", "demo-pg"),
        "port": int(os.getenv("DEMO_PG_PORT", "5432")),
        "database": os.getenv("DEMO_PG_DB", "demo_ecommerce"),
        "username": ro_user,
        "password": ro_password,
        "options": {"read_only": True},
    }
    mysql_payload: dict[str, object] = {
        "name": "demo-mysql",
        "dialect": "mysql",
        "host": os.getenv("DEMO_MYSQL_HOST", "demo-mysql"),
        "port": int(os.getenv("DEMO_MYSQL_PORT", "3306")),
        "database": os.getenv("DEMO_MYSQL_DATABASE", "core"),
        "username": ro_user,
        "password": ro_password,
        "options": {"read_only": True},
    }

    admin_user = os.getenv("DEMO_ADMIN_USER", "admin")
    admin_password = os.environ.get("DEV_ADMIN_PASSWORD", "")
    with httpx.Client(base_url=api_url, timeout=60.0) as client:
        if admin_password:
            login_resp = client.post(
                "/api/v1/auth/login",
                json={"username": admin_user, "password": admin_password},
            )
            login_resp.raise_for_status()
            token = login_resp.json()["access_token"]
            client.headers["Authorization"] = f"Bearer {token}"

        list_resp = client.get("/api/v1/data-sources")
        list_resp.raise_for_status()
        existing_names = {item["name"] for item in list_resp.json()}
        _ensure_source(client, existing_names, pg_payload)
        _ensure_source(client, existing_names, mysql_payload)

        sync_resp = client.post("/api/v1/context/sync", json={})
        sync_resp.raise_for_status()
        sync_data = sync_resp.json()
        if isinstance(sync_data, list):
            statuses = ", ".join(str(item.get("status", "ok")) for item in sync_data) or "ok"
            print(f"Synced CECG context graph ({len(sync_data)} runs: {statuses})")
        else:
            print(f"Synced CECG context graph: {sync_data.get('status', 'ok')}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
