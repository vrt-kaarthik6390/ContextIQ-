"""Normalized Pydantic schemas for database metadata, schemas, relationships, and queries."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

NormalizedType = Literal[
    "string",
    "integer",
    "decimal",
    "boolean",
    "date",
    "timestamp",
    "json",
    "binary",
    "other",
]
TableKind = Literal["table", "view", "materialized_view"]


class ConnectionConfig(BaseModel):
    """Runtime connection configuration passed to a DatabaseAdapter."""

    dialect: str
    host: str
    port: int
    database: str
    username: str
    password: str = Field(repr=False)
    options: dict[str, Any] = Field(default_factory=dict)


class ConnectionTestResult(BaseModel):
    """Outcome of a database connectivity check."""

    ok: bool
    dialect: str
    latency_ms: float
    server_version: str | None = None
    detail: str | None = None


class DatabaseInfo(BaseModel):
    """Catalog-level database metadata."""

    name: str
    owner: str | None = None
    encoding: str | None = None


class SchemaInfo(BaseModel):
    """Schema (or logical namespace/database) metadata."""

    name: str
    owner: str | None = None
    description: str | None = None


class TableInfo(BaseModel):
    """Summary metadata for a table, view, or materialized view."""

    schema_name: str
    name: str
    kind: TableKind
    description: str | None = None
    row_estimate: int | None = None


class ColumnInfo(BaseModel):
    """Column metadata with raw vendor type and ContextIQ normalized type."""

    name: str
    data_type: str
    normalized_type: NormalizedType
    nullable: bool
    default: str | None = None
    is_pk: bool = False
    description: str | None = None
    ordinal: int


class ForeignKey(BaseModel):
    """Declared or inferred relationship edge between two columns."""

    constraint_name: str | None = None
    source_schema: str
    source_table: str
    source_column: str
    target_schema: str
    target_table: str
    target_column: str
    inferred: bool = False
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class TableSchema(BaseModel):
    """Full structural definition for a table or view."""

    schema_name: str
    table_name: str
    kind: TableKind
    description: str | None = None
    row_estimate: int | None = None
    columns: list[ColumnInfo]
    primary_keys: list[str]
    foreign_keys: list[ForeignKey]


class ViewDefinition(BaseModel):
    """SQL definition for a database view or materialized view."""

    schema_name: str
    name: str
    definition: str
    description: str | None = None


class QueryResult(BaseModel):
    """Bounded read-only query result."""

    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    truncated: bool
    elapsed_ms: float
