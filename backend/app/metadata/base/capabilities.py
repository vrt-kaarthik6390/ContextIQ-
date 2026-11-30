"""Capability flags declared by each MetadataAdapter provider."""

from pydantic import BaseModel


class ProviderCapabilities(BaseModel):
    """Explicit feature flags declared per metadata catalog provider."""

    search: bool = False
    assets: bool = False
    schema: bool = False
    owners: bool = False
    glossary: bool = False
    lineage: bool = False
    column_lineage: bool = False
    quality: bool = False
    mcp_available: bool = False
