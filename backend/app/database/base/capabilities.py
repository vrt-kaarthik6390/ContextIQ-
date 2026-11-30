"""Capability declarations for database adapters."""

from pydantic import BaseModel


class DatabaseCapabilities(BaseModel):
    """Explicit capability flags declared by each DatabaseAdapter implementation."""

    schema_discovery: bool = False
    foreign_keys: bool = False
    view_definitions: bool = False
    comments: bool = False
    query_execution: bool = False
    column_statistics: bool = False
    native_lineage: bool = False
    transactional_queries: bool = False
    supports_schemas: bool = False
