"""MySQL 8.x database adapter backed by SQLAlchemy 2 async + asyncmy."""

from __future__ import annotations

import asyncio
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.database.base.adapter import (
    AdapterConnectionError,
    DatabaseAdapter,
    QueryExecutionError,
    SchemaNotFoundError,
)
from app.database.base.capabilities import DatabaseCapabilities
from app.database.base.models import (
    ColumnInfo,
    ConnectionConfig,
    ConnectionTestResult,
    DatabaseInfo,
    ForeignKey,
    QueryResult,
    SchemaInfo,
    TableInfo,
    TableKind,
    TableSchema,
    ViewDefinition,
)
from app.database.base.types import normalize_vendor_type

_SYSTEM_SCHEMAS = ("information_schema", "mysql", "performance_schema", "sys")


def _serialize_value(value: Any) -> Any:
    """Convert database values into JSON-friendly Python primitives."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    return value


class MySQLAdapter(DatabaseAdapter):
    """Adapter for MySQL 8.x using asyncmy."""

    _CAPABILITIES = DatabaseCapabilities(
        schema_discovery=True,
        foreign_keys=True,
        view_definitions=True,
        comments=True,
        query_execution=True,
        column_statistics=True,
        native_lineage=False,
        transactional_queries=True,
        supports_schemas=False,
    )

    def __init__(self, config: ConnectionConfig) -> None:
        super().__init__(config)
        self._engine: AsyncEngine | None = None

    @property
    def dialect(self) -> str:
        """Return SQLGlot dialect name."""
        return "mysql"

    @property
    def capabilities(self) -> DatabaseCapabilities:
        """Return declared MySQL capabilities."""
        return self._CAPABILITIES

    async def connect(self) -> None:
        """Create the async SQLAlchemy engine pool."""
        if self._engine is not None:
            return
        url = URL.create(
            drivername="mysql+asyncmy",
            username=self.config.username,
            password=self.config.password,
            host=self.config.host,
            port=self.config.port,
            database=self.config.database,
        )
        pool_size = int(self.config.options.get("pool_size", 5))
        max_overflow = int(self.config.options.get("max_overflow", 5))
        self._engine = create_async_engine(
            url,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_pre_ping=True,
        )

    def _require_engine(self) -> AsyncEngine:
        if self._engine is None:
            raise AdapterConnectionError("MySQL adapter is not connected")
        return self._engine

    async def test_connection(self) -> ConnectionTestResult:
        """Verify MySQL connectivity and retrieve server version."""
        await self.connect()
        engine = self._require_engine()
        start = time.perf_counter()
        try:
            async with engine.connect() as conn:
                row = (await conn.execute(text("SELECT VERSION()"))).first()
        except Exception as exc:
            latency_ms = round((time.perf_counter() - start) * 1000, 2)
            raise AdapterConnectionError(f"MySQL connection failed: {type(exc).__name__}") from exc

        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        version_str = str(row[0]) if row and row[0] else None
        return ConnectionTestResult(
            ok=True,
            dialect=self.dialect,
            latency_ms=latency_ms,
            server_version=version_str,
        )

    async def discover_databases(self) -> list[DatabaseInfo]:
        """List accessible user databases in MySQL."""
        await self.connect()
        engine = self._require_engine()
        sql = text(
            """
            SELECT SCHEMA_NAME AS name,
                   DEFAULT_CHARACTER_SET_NAME AS encoding
            FROM information_schema.SCHEMATA
            WHERE SCHEMA_NAME NOT IN ('information_schema', 'mysql', 'performance_schema', 'sys')
            ORDER BY SCHEMA_NAME
            """
        )
        async with engine.connect() as conn:
            rows = (await conn.execute(sql)).mappings().all()
        return [DatabaseInfo(name=r["name"], encoding=r["encoding"]) for r in rows]

    async def discover_schemas(self) -> list[SchemaInfo]:
        """Treat accessible non-system MySQL databases as logical schemas."""
        dbs = await self.discover_databases()
        return [SchemaInfo(name=db.name) for db in dbs]

    async def discover_tables(self, schema: str | None = None) -> list[TableInfo]:
        """List tables and views from information_schema.TABLES."""
        await self.connect()
        engine = self._require_engine()
        sql = text(
            """
            SELECT TABLE_SCHEMA AS schema_name,
                   TABLE_NAME AS name,
                   CASE
                       WHEN TABLE_TYPE = 'VIEW' THEN 'view'
                       ELSE 'table'
                   END AS kind,
                   CASE
                       WHEN TABLE_TYPE = 'VIEW' AND TABLE_COMMENT = 'VIEW' THEN NULL
                       ELSE NULLIF(TABLE_COMMENT, '')
                   END AS description,
                   TABLE_ROWS AS row_estimate
            FROM information_schema.TABLES
            WHERE TABLE_SCHEMA NOT IN ('information_schema', 'mysql', 'performance_schema', 'sys')
              AND (:schema_name IS NULL OR TABLE_SCHEMA = :schema_name)
            ORDER BY TABLE_SCHEMA, TABLE_NAME
            """
        )
        async with engine.connect() as conn:
            rows = (await conn.execute(sql, {"schema_name": schema})).mappings().all()

        results: list[TableInfo] = []
        for r in rows:
            kind: TableKind = r["kind"]
            row_est = int(r["row_estimate"]) if r["row_estimate"] is not None else None
            results.append(
                TableInfo(
                    schema_name=r["schema_name"],
                    name=r["name"],
                    kind=kind,
                    description=r["description"],
                    row_estimate=row_est,
                )
            )
        return results

    async def get_table_schema(self, schema: str, table: str) -> TableSchema:
        """Fetch full column, PK, and FK metadata for a MySQL table or view."""
        await self.connect()
        engine = self._require_engine()

        table_sql = text(
            """
            SELECT CASE
                       WHEN TABLE_TYPE = 'VIEW' THEN 'view'
                       ELSE 'table'
                   END AS kind,
                   CASE
                       WHEN TABLE_TYPE = 'VIEW' AND TABLE_COMMENT = 'VIEW' THEN NULL
                       ELSE NULLIF(TABLE_COMMENT, '')
                   END AS description,
                   TABLE_ROWS AS row_estimate
            FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = :schema_name
              AND TABLE_NAME = :table_name
            """
        )

        cols_sql = text(
            """
            SELECT COLUMN_NAME AS name,
                   COLUMN_TYPE AS column_type,
                   DATA_TYPE AS data_type,
                   IS_NULLABLE AS is_nullable,
                   COLUMN_DEFAULT AS column_default,
                   COLUMN_KEY AS column_key,
                   NULLIF(COLUMN_COMMENT, '') AS description,
                   ORDINAL_POSITION AS ordinal
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = :schema_name
              AND TABLE_NAME = :table_name
            ORDER BY ORDINAL_POSITION
            """
        )

        async with engine.connect() as conn:
            tbl_row = (
                (await conn.execute(table_sql, {"schema_name": schema, "table_name": table}))
                .mappings()
                .first()
            )
            if tbl_row is None:
                raise SchemaNotFoundError(f"Object {schema}.{table} was not found")

            col_rows = (
                (await conn.execute(cols_sql, {"schema_name": schema, "table_name": table}))
                .mappings()
                .all()
            )

        columns = [
            ColumnInfo(
                name=r["name"],
                data_type=r["column_type"] or r["data_type"],
                normalized_type=normalize_vendor_type(
                    self.dialect,
                    r["column_type"] or r["data_type"],
                ),
                nullable=(str(r["is_nullable"]).upper() == "YES"),
                default=(str(r["column_default"]) if r["column_default"] is not None else None),
                is_pk=(str(r["column_key"]).upper() == "PRI"),
                description=r["description"],
                ordinal=int(r["ordinal"]),
            )
            for r in col_rows
        ]
        primary_keys = [col.name for col in columns if col.is_pk]
        all_fks = await self.get_relationships(schema=schema)
        table_fks = [fk for fk in all_fks if fk.source_table == table]

        kind: TableKind = tbl_row["kind"]
        row_est = int(tbl_row["row_estimate"]) if tbl_row["row_estimate"] is not None else None
        return TableSchema(
            schema_name=schema,
            table_name=table,
            kind=kind,
            description=tbl_row["description"],
            row_estimate=row_est,
            columns=columns,
            primary_keys=primary_keys,
            foreign_keys=table_fks,
        )

    async def get_relationships(self, schema: str | None = None) -> list[ForeignKey]:
        """Extract declared foreign key constraints from information_schema."""
        await self.connect()
        engine = self._require_engine()
        sql = text(
            """
            SELECT CONSTRAINT_NAME AS constraint_name,
                   TABLE_SCHEMA AS source_schema,
                   TABLE_NAME AS source_table,
                   COLUMN_NAME AS source_column,
                   REFERENCED_TABLE_SCHEMA AS target_schema,
                   REFERENCED_TABLE_NAME AS target_table,
                   REFERENCED_COLUMN_NAME AS target_column
            FROM information_schema.KEY_COLUMN_USAGE
            WHERE REFERENCED_TABLE_NAME IS NOT NULL
              AND TABLE_SCHEMA NOT IN ('information_schema', 'mysql', 'performance_schema', 'sys')
              AND (:schema_name IS NULL OR TABLE_SCHEMA = :schema_name)
            ORDER BY TABLE_SCHEMA, TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION
            """
        )
        async with engine.connect() as conn:
            rows = (await conn.execute(sql, {"schema_name": schema})).mappings().all()

        return [
            ForeignKey(
                constraint_name=r["constraint_name"],
                source_schema=r["source_schema"],
                source_table=r["source_table"],
                source_column=r["source_column"],
                target_schema=r["target_schema"],
                target_table=r["target_table"],
                target_column=r["target_column"],
                inferred=False,
                confidence=1.0,
            )
            for r in rows
        ]

    async def get_view_definitions(self, schema: str | None = None) -> list[ViewDefinition]:
        """Return view definitions from information_schema.VIEWS."""
        await self.connect()
        engine = self._require_engine()
        sql = text(
            """
            SELECT TABLE_SCHEMA AS schema_name,
                   TABLE_NAME AS name,
                   VIEW_DEFINITION AS definition
            FROM information_schema.VIEWS
            WHERE TABLE_SCHEMA NOT IN ('information_schema', 'mysql', 'performance_schema', 'sys')
              AND (:schema_name IS NULL OR TABLE_SCHEMA = :schema_name)
            ORDER BY TABLE_SCHEMA, TABLE_NAME
            """
        )
        async with engine.connect() as conn:
            rows = (await conn.execute(sql, {"schema_name": schema})).mappings().all()

        return [
            ViewDefinition(
                schema_name=r["schema_name"],
                name=r["name"],
                definition=r["definition"] or "",
                description=None,
            )
            for r in rows
        ]

    async def execute_query(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        max_rows: int = 1000,
        timeout_seconds: float = 15.0,
    ) -> QueryResult:
        """Execute a bounded query inside a READ ONLY transaction with max_execution_time."""
        if not sql.strip():
            raise QueryExecutionError("SQL query must not be empty")
        if max_rows < 1:
            raise QueryExecutionError("max_rows must be >= 1")

        await self.connect()
        engine = self._require_engine()
        timeout_ms = max(1, int(timeout_seconds * 1000))
        start = time.perf_counter()

        async def _run() -> QueryResult:
            async with engine.connect() as conn:
                await conn.execute(text("SET SESSION TRANSACTION READ ONLY"))
                await conn.execute(text(f"SET SESSION max_execution_time = {timeout_ms}"))
                await conn.commit()
                async with conn.begin() as tx:
                    try:
                        result = await conn.execute(text(sql), params or {})
                        if not result.returns_rows:
                            raise QueryExecutionError("Query did not return rows")
                        columns = list(result.keys())
                        fetched = result.fetchmany(max_rows + 1)
                        truncated = len(fetched) > max_rows
                        sliced = fetched[:max_rows]
                        rows = [
                            {
                                col: _serialize_value(val)
                                for col, val in zip(columns, row, strict=True)
                            }
                            for row in sliced
                        ]
                        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
                        return QueryResult(
                            columns=columns,
                            rows=rows,
                            row_count=len(rows),
                            truncated=truncated,
                            elapsed_ms=elapsed_ms,
                        )
                    finally:
                        await tx.rollback()

        try:
            return await asyncio.wait_for(_run(), timeout=timeout_seconds + 0.5)
        except QueryExecutionError:
            raise
        except Exception as exc:
            raise QueryExecutionError(f"MySQL query execution failed: {exc}") from exc

    async def close(self) -> None:
        """Dispose the async engine pool."""
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
