"""Canonical key generation, hashing, payload capping, and non-lossy metadata merging."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from app.metadata.normalization.asset_normalizer import normalize_qualified_name

PROVIDER_DESCRIPTION_PRIORITY: dict[str, int] = {
    "openmetadata": 100,
    "datahub": 95,
    "local_registry": 90,
    "document": 80,
    "postgres_adapter": 50,
    "mysql_adapter": 50,
}

DEFAULT_PROVIDER_PRIORITY = 40
MAX_RAW_PAYLOAD_BYTES = 8192


def make_canonical_key(entity_type: str, qualified_name: str) -> str:
    """Build deterministic `<type>:<normalized_qualified_name>` canonical key."""
    etype = entity_type.strip().lower()
    raw = qualified_name.strip()
    if etype in ("dataset", "view", "materialized_view"):
        norm_type = "dataset"
        norm_qn = normalize_qualified_name(raw)
    elif etype == "column":
        norm_type = "column"
        parts = [p.strip().lower() for p in raw.split(".") if p.strip()]
        norm_qn = f"{parts[-3]}.{parts[-2]}.{parts[-1]}" if len(parts) >= 3 else raw.lower()
    else:
        norm_type = etype
        norm_qn = " ".join(raw.lower().split())
    return f"{norm_type}:{norm_qn}"


def compute_raw_hash(payload: Any) -> str:
    """Compute SHA-256 hex digest over deterministically serialized JSON payload."""
    serialized = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def cap_raw_payload(
    payload: dict[str, Any], max_bytes: int = MAX_RAW_PAYLOAD_BYTES
) -> dict[str, Any]:
    """Return raw payload untouched if under limit, otherwise bounded summary metadata."""
    serialized = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    raw_bytes = len(serialized.encode("utf-8"))
    if raw_bytes <= max_bytes:
        return payload
    preview: dict[str, Any] = {
        "_truncated": True,
        "_original_bytes": raw_bytes,
    }
    for key in ("id", "name", "fullyQualifiedName", "urn", "tableType", "type", "description"):
        if key in payload and payload[key] is not None:
            val = payload[key]
            if isinstance(val, str) and len(val) > 512:
                val = val[:512] + "..."
            preview[key] = val
    return preview


def _provider_priority(provider: str) -> int:
    return PROVIDER_DESCRIPTION_PRIORITY.get(provider.strip().lower(), DEFAULT_PROVIDER_PRIORITY)


def merge_description(
    existing_desc: str | None,
    existing_attrs: dict[str, Any] | None,
    incoming_desc: str | None,
    incoming_provider: str,
) -> tuple[str | None, dict[str, Any]]:
    """Merge entity descriptions without losing lower-priority or historical descriptions.

    Priority order:
      openmetadata (100) > datahub (95) > local_registry (90) > document (80)
      > postgres_adapter / mysql_adapter (50) > other (40).

    All non-empty per-provider descriptions are preserved in
    `attributes["description_sources"]`.
    """
    attrs = dict(existing_attrs or {})
    sources_raw = attrs.get("description_sources")
    sources: dict[str, str] = (
        {str(k): str(v) for k, v in sources_raw.items() if v}
        if isinstance(sources_raw, dict)
        else {}
    )

    if existing_desc and existing_desc.strip() and not sources:
        prev_provider = str(attrs.get("description_winner_provider") or "manual")
        sources[prev_provider] = existing_desc.strip()

    cleaned_incoming = incoming_desc.strip() if incoming_desc else ""
    if cleaned_incoming:
        sources[incoming_provider] = cleaned_incoming

    if not sources:
        return existing_desc, attrs

    winner_provider, winner_desc = min(
        sources.items(),
        key=lambda item: (-_provider_priority(item[0]), item[0]),
    )
    attrs["description_sources"] = sources
    attrs["description_winner_provider"] = winner_provider
    return winner_desc, attrs


def merge_attributes(
    existing_attrs: dict[str, Any] | None, new_attrs: dict[str, Any]
) -> dict[str, Any]:
    """Merge non-empty JSONB attributes while accumulating list values without duplicates."""
    merged = dict(existing_attrs or {})
    for key, val in new_attrs.items():
        if val is None or key in ("description_sources", "description_winner_provider"):
            continue
        if isinstance(val, list) and isinstance(merged.get(key), list):
            seen = list(merged[key])
            for item in val:
                if item not in seen:
                    seen.append(item)
            merged[key] = seen
        else:
            merged[key] = val
    return merged
