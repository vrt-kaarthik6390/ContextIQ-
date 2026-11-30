"""Facade mapping provider payloads to canonical ContextIQ metadata models."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.metadata.base.models import (
    GlossaryTerm,
    LineageGraph,
    MetadataAsset,
    QualityStatus,
)
from app.metadata.normalization.asset_normalizer import (
    normalize_datahub_asset,
    normalize_datahub_glossary_term,
    normalize_openmetadata_asset,
    normalize_openmetadata_glossary_term,
    normalize_openmetadata_quality,
    normalize_qualified_name,
)
from app.metadata.normalization.lineage_normalizer import (
    normalize_datahub_lineage,
    normalize_openmetadata_lineage,
)

__all__ = [
    "normalize_datahub_asset",
    "normalize_datahub_glossary_term",
    "normalize_datahub_lineage",
    "normalize_openmetadata_asset",
    "normalize_openmetadata_glossary_term",
    "normalize_openmetadata_lineage",
    "normalize_openmetadata_quality",
    "normalize_qualified_name",
]


def map_asset(
    provider: str,
    payload: dict[str, Any],
    retrieved_at: datetime | None = None,
) -> MetadataAsset:
    """Dispatch raw asset payload normalization by provider name."""
    if provider == "openmetadata":
        return normalize_openmetadata_asset(payload, retrieved_at=retrieved_at)
    if provider == "datahub":
        return normalize_datahub_asset(payload, retrieved_at=retrieved_at)
    raise ValueError(f"No asset normalizer registered for provider '{provider}'")


def map_glossary_term(
    provider: str,
    payload: dict[str, Any],
    retrieved_at: datetime | None = None,
) -> GlossaryTerm:
    """Dispatch glossary term payload normalization by provider name."""
    if provider == "openmetadata":
        return normalize_openmetadata_glossary_term(payload, retrieved_at=retrieved_at)
    if provider == "datahub":
        return normalize_datahub_glossary_term(payload, retrieved_at=retrieved_at)
    raise ValueError(f"No glossary normalizer registered for provider '{provider}'")


def map_lineage(
    provider: str,
    root_asset: MetadataAsset,
    payload: dict[str, Any],
    downstream_payload: dict[str, Any] | None = None,
    retrieved_at: datetime | None = None,
) -> LineageGraph:
    """Dispatch lineage payload normalization by provider name."""
    if provider == "openmetadata":
        return normalize_openmetadata_lineage(root_asset, payload, retrieved_at=retrieved_at)
    if provider == "datahub":
        return normalize_datahub_lineage(
            root_asset,
            upstream_payload=payload,
            downstream_payload=downstream_payload,
            retrieved_at=retrieved_at,
        )
    raise ValueError(f"No lineage normalizer registered for provider '{provider}'")


def map_quality(
    provider: str,
    asset_id: str,
    payload: dict[str, Any],
    retrieved_at: datetime | None = None,
) -> QualityStatus:
    """Dispatch data quality status normalization by provider name."""
    if provider == "openmetadata":
        return normalize_openmetadata_quality(asset_id, payload, retrieved_at=retrieved_at)
    raise ValueError(f"No quality normalizer registered for provider '{provider}'")
