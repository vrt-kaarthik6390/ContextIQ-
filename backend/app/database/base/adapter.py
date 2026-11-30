"""Abstract DatabaseAdapter interface and domain exceptions."""

from __future__ import annotations

from abc import ABC, abstractmethod
from types import TracebackType
from typing import Any, Self

from app.database.base.capabilities import DatabaseCapabilities
from app.database.base.models import (
    ConnectionConfig,
    ConnectionTestResult,
    DatabaseInfo,
    ForeignKey,
    QueryResult,
    SchemaInfo,
    TableInfo,
    TableSchema,
    ViewDefinition,
)


class DatabaseAdapterError(Exception):
    """Base error raised by database adapters."""


class AdapterConnectionError(DatabaseAdapterError):
    """Raised when connecting to or pinging a target database fails."""


class SchemaNotFoundError(DatabaseAdapterError):
    """Raised when a requested schema or table does not exist."""


class QueryExecutionError(DatabaseAdapterError):
    """Raised when a read-only query fails, times out, or violates read-only mode."""


class DatabaseAdapter(ABC):
    """Abstract interface implemented by every database vendor adapter."""

    def __init__(self, config: ConnectionConfig) -> None:
        self.config = config

    @property
    @abstractmethod
    def dialect(self) -> str:
        """Return the SQLGlot-compatible dialect name for this adapter."""

    @property
    @abstractmethod
    def capabilities(self) -> DatabaseCapabilities:
        """Declare supported features for this adapter without global assumptions."""

    @abstractmethod
    async def connect(self) -> None:
        """Initialize underlying driver pool or client."""

    @abstractmethod
    async def test_connection(self) -> ConnectionTestResult:
        """Verify live connectivity and return latency and server version."""

    @abstractmethod
    async def discover_databases(self) -> list[DatabaseInfo]:
        """List accessible databases on the target server."""

    @abstractmethod
    async def discover_schemas(self) -> list[SchemaInfo]:
        """List accessible user schemas (or logical databases for schema-less engines)."""

    @abstractmethod
    async def discover_tables(self, schema: str | None = None) -> list[TableInfo]:
        """List tables, views, and materialized views optionally filtered by schema."""

    @abstractmethod
    async def get_table_schema(self, schema: str, table: str) -> TableSchema:
        """Return full column, primary key, and foreign key metadata for one object."""

    @abstractmethod
    async def get_relationships(self, schema: str | None = None) -> list[ForeignKey]:
        """Return declared foreign key relationships."""

    @abstractmethod
    async def get_view_definitions(self, schema: str | None = None) -> list[ViewDefinition]:
        """Return SQL definitions for views (and materialized views where supported)."""

    @abstractmethod
    async def execute_query(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        max_rows: int = 1000,
        timeout_seconds: float = 15.0,
    ) -> QueryResult:
        """Execute a bounded read-only query with timeout and row limit enforcement."""

    @abstractmethod
    async def close(self) -> None:
        """Release driver pools and open network resources."""

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()
