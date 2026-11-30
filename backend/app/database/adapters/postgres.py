"""PostgreSQL database adapter backed by SQLAlchemy 2 async + asyncpg."""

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


class PostgresAdapter(DatabaseAdapter):
    """Adapter for PostgreSQL 14+ using asyncpg."""

    _CAPABILITIES = DatabaseCapabilities(
        schema_discovery=True,
        foreign_keys=True,
        view_definitions=True,
        comments=True,
        query_execution=True,
        column_statistics=True,
        native_lineage=False,
        transactional_queries=True,
        supports_schemas=True,
    )

    def __init__(self, config: ConnectionConfig) -> None:
        super().__init__(config)
        self._engine: AsyncEngine | None = None

    @property
    def dialect(self) -> str:
        """Return SQLGlot dialect name."""
        return "postgres"

    @property
    def capabilities(self) -> DatabaseCapabilities:
        """Return declared PostgreSQL capabilities."""
        return self._CAPABILITIES

    async def connect(self) -> None:
        """Create the async SQLAlchemy engine pool."""
        if self._engine is not None:
            return
        url = URL.create(
            drivername="postgresql+asyncpg",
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
            raise AdapterConnectionError("PostgreSQL adapter is not connected")
        return self._engine

    async def test_connection(self) -> ConnectionTestResult:
        """Verify PostgreSQL connectivity and retrieve server version."""
        await self.connect()
        engine = self._require_engine()
        start = time.perf_counter()
        try:
            async with engine.connect() as conn:
                row = (await conn.execute(text("SELECT version()"))).first()
        except Exception as exc:
            latency_ms = round((time.perf_counter() - start) * 1000, 2)
            raise AdapterConnectionError(
                f"PostgreSQL connection failed: {type(exc).__name__}"
            ) from exc

        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        version_str = str(row[0]) if row and row[0] else None
        return ConnectionTestResult(
            ok=True,
            dialect=self.dialect,
            latency_ms=latency_ms,
            server_version=version_str,
        )

    async def discover_databases(self) -> list[DatabaseInfo]:
        """List non-template databases visible on the PostgreSQL cluster."""
        await self.connect()
        engine = self._require_engine()
        sql = text(
            """
            SELECT d.datname AS name,
                   pg_catalog.pg_get_userbyid(d.datdba) AS owner,
                   pg_catalog.pg_encoding_to_char(d.encoding) AS encoding
            FROM pg_catalog.pg_database d
            WHERE NOT d.datistemplate
            ORDER BY d.datname
            """
        )
        async with engine.connect() as conn:
            rows = (await conn.execute(sql)).mappings().all()
        return [
            DatabaseInfo(name=r["name"], owner=r["owner"], encoding=r["encoding"]) for r in rows
        ]

    async def discover_schemas(self) -> list[SchemaInfo]:
        """List non-system schemas in the connected database."""
        await self.connect()
        engine = self._require_engine()
        sql = text(
            """
            SELECT n.nspname AS name,
                   pg_catalog.pg_get_userbyid(n.nspowner) AS owner,
                   pg_catalog.obj_description(n.oid, 'pg_namespace') AS description
            FROM pg_catalog.pg_namespace n
            WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
              AND n.nspname NOT LIKE 'pg_toast%'
              AND n.nspname NOT LIKE 'pg_temp_%'
            ORDER BY n.nspname
            """
        )
        async with engine.connect() as conn:
            rows = (await conn.execute(sql)).mappings().all()
        return [
            SchemaInfo(name=r["name"], owner=r["owner"], description=r["description"]) for r in rows
        ]

    async def discover_tables(self, schema: str | None = None) -> list[TableInfo]:
        """List user tables, views, and materialized views."""
        await self.connect()
        engine = self._require_engine()
        sql = text(
            """
            SELECT n.nspname AS schema_name,
                   c.relname AS name,
                   CASE c.relkind
                       WHEN 'v' THEN 'view'
                       WHEN 'm' THEN 'materialized_view'
                       ELSE 'table'
                   END AS kind,
                   pg_catalog.obj_description(c.oid, 'pg_class') AS description,
                   CASE
                       WHEN c.relkind IN ('r', 'p', 'm') AND c.reltuples >= 0
                           THEN c.reltuples::bigint
                       ELSE NULL
                   END AS row_estimate
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p', 'v', 'm')
              AND n.nspname NOT IN ('pg_catalog', 'information_schema')
              AND n.nspname NOT LIKE 'pg_toast%'
              AND n.nspname NOT LIKE 'pg_temp_%'
              AND (CAST(:schema_name AS TEXT) IS NULL OR n.nspname = CAST(:schema_name AS TEXT))
            ORDER BY n.nspname, c.relname
            """
        )
        async with engine.connect() as conn:
            rows = (await conn.execute(sql, {"schema_name": schema})).mappings().all()

        results: list[TableInfo] = []
        for r in rows:
            kind: TableKind = r["kind"]
            results.append(
                TableInfo(
                    schema_name=r["schema_name"],
                    name=r["name"],
                    kind=kind,
                    description=r["description"],
                    row_estimate=r["row_estimate"],
                )
            )
        return results

    async def get_table_schema(self, schema: str, table: str) -> TableSchema:
        """Fetch full column, PK, and FK metadata for a PostgreSQL table/view."""
        await self.connect()
        engine = self._require_engine()

        table_sql = text(
            """
            SELECT c.oid AS rel_oid,
                   CASE c.relkind
                       WHEN 'v' THEN 'view'
                       WHEN 'm' THEN 'materialized_view'
                       ELSE 'table'
                   END AS kind,
                   pg_catalog.obj_description(c.oid, 'pg_class') AS description,
                   CASE
                       WHEN c.relkind IN ('r', 'p', 'm') AND c.reltuples >= 0
                           THEN c.reltuples::bigint
                       ELSE NULL
                   END AS row_estimate
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = :schema_name
              AND c.relname = :table_name
              AND c.relkind IN ('r', 'p', 'v', 'm')
            """
        )

        cols_sql = text(
            """
            SELECT a.attname AS name,
                   pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
                   NOT a.attnotnull AS nullable,
                   pg_catalog.pg_get_expr(ad.adbin, ad.adrelid) AS column_default,
                   pg_catalog.col_description(a.attrelid, a.attnum) AS description,
                   a.attnum AS ordinal,
                   EXISTS (
                       SELECT 1
                       FROM pg_catalog.pg_constraint con
                       WHERE con.conrelid = a.attrelid
                         AND con.contype = 'p'
                         AND a.attnum = ANY(con.conkey)
                   ) AS is_pk
            FROM pg_catalog.pg_attribute a
            LEFT JOIN pg_catalog.pg_attrdef ad
              ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
            WHERE a.attrelid = :rel_oid
              AND a.attnum > 0
              AND NOT a.attisdropped
            ORDER BY a.attnum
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
                (await conn.execute(cols_sql, {"rel_oid": tbl_row["rel_oid"]})).mappings().all()
            )

        columns = [
            ColumnInfo(
                name=r["name"],
                data_type=r["data_type"],
                normalized_type=normalize_vendor_type(self.dialect, r["data_type"]),
                nullable=bool(r["nullable"]),
                default=r["column_default"],
                is_pk=bool(r["is_pk"]),
                description=r["description"],
                ordinal=int(r["ordinal"]),
            )
            for r in col_rows
        ]
        primary_keys = [col.name for col in columns if col.is_pk]
        all_fks = await self.get_relationships(schema=schema)
        table_fks = [fk for fk in all_fks if fk.source_table == table]

        kind: TableKind = tbl_row["kind"]
        return TableSchema(
            schema_name=schema,
            table_name=table,
            kind=kind,
            description=tbl_row["description"],
            row_estimate=tbl_row["row_estimate"],
            columns=columns,
            primary_keys=primary_keys,
            foreign_keys=table_fks,
        )

    async def get_relationships(self, schema: str | None = None) -> list[ForeignKey]:
        """Extract declared foreign key constraints from pg_catalog."""
        await self.connect()
        engine = self._require_engine()
        sql = text(
            """
            SELECT con.conname AS constraint_name,
                   ns_src.nspname AS source_schema,
                   rel_src.relname AS source_table,
                   att_src.attname AS source_column,
                   ns_tgt.nspname AS target_schema,
                   rel_tgt.relname AS target_table,
                   att_tgt.attname AS target_column
            FROM pg_catalog.pg_constraint con
            JOIN pg_catalog.pg_class rel_src ON rel_src.oid = con.conrelid
            JOIN pg_catalog.pg_namespace ns_src ON ns_src.oid = rel_src.relnamespace
            JOIN pg_catalog.pg_class rel_tgt ON rel_tgt.oid = con.confrelid
            JOIN pg_catalog.pg_namespace ns_tgt ON ns_tgt.oid = rel_tgt.relnamespace
            JOIN LATERAL UNNEST(con.conkey, con.confkey)
                WITH ORDINALITY AS cols(src_attnum, tgt_attnum, ord) ON TRUE
            JOIN pg_catalog.pg_attribute att_src
              ON att_src.attrelid = con.conrelid AND att_src.attnum = cols.src_attnum
            JOIN pg_catalog.pg_attribute att_tgt
              ON att_tgt.attrelid = con.confrelid AND att_tgt.attnum = cols.tgt_attnum
            WHERE con.contype = 'f'
              AND (
                  CAST(:schema_name AS TEXT) IS NULL
                  OR ns_src.nspname = CAST(:schema_name AS TEXT)
              )
            ORDER BY ns_src.nspname, rel_src.relname, con.conname, cols.ord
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
        """Return view and materialized view definitions."""
        await self.connect()
        engine = self._require_engine()
        sql = text(
            """
            SELECT v.schemaname AS schema_name,
                   v.viewname AS name,
                   v.definition AS definition,
                   pg_catalog.obj_description(c.oid, 'pg_class') AS description
            FROM pg_catalog.pg_views v
            JOIN pg_catalog.pg_namespace n ON n.nspname = v.schemaname
            JOIN pg_catalog.pg_class c ON c.relnamespace = n.oid AND c.relname = v.viewname
            WHERE v.schemaname NOT IN ('pg_catalog', 'information_schema')
              AND (CAST(:schema_name AS TEXT) IS NULL OR v.schemaname = CAST(:schema_name AS TEXT))
            UNION ALL
            SELECT m.schemaname AS schema_name,
                   m.matviewname AS name,
                   m.definition AS definition,
                   pg_catalog.obj_description(c.oid, 'pg_class') AS description
            FROM pg_catalog.pg_matviews m
            JOIN pg_catalog.pg_namespace n ON n.nspname = m.schemaname
            JOIN pg_catalog.pg_class c ON c.relnamespace = n.oid AND c.relname = m.matviewname
            WHERE m.schemaname NOT IN ('pg_catalog', 'information_schema')
              AND (CAST(:schema_name AS TEXT) IS NULL OR m.schemaname = CAST(:schema_name AS TEXT))
            ORDER BY schema_name, name
            """
        )
        async with engine.connect() as conn:
            rows = (await conn.execute(sql, {"schema_name": schema})).mappings().all()

        return [
            ViewDefinition(
                schema_name=r["schema_name"],
                name=r["name"],
                definition=r["definition"] or "",
                description=r["description"],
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
        """Execute a bounded query inside a READ ONLY transaction with statement_timeout."""
        if not sql.strip():
            raise QueryExecutionError("SQL query must not be empty")
        if max_rows < 1:
            raise QueryExecutionError("max_rows must be >= 1")

        await self.connect()
        engine = self._require_engine()
        timeout_ms = max(1, int(timeout_seconds * 1000))
        start = time.perf_counter()

        async def _run() -> QueryResult:
            async with engine.connect() as conn, conn.begin() as tx:
                try:
                    await conn.execute(text("SET LOCAL TRANSACTION READ ONLY"))
                    await conn.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))
                    result = await conn.execute(text(sql), params or {})
                    if not result.returns_rows:
                        raise QueryExecutionError("Query did not return rows")
                    columns = list(result.keys())
                    fetched = result.fetchmany(max_rows + 1)
                    truncated = len(fetched) > max_rows
                    sliced = fetched[:max_rows]
                    rows = [
                        {col: _serialize_value(val) for col, val in zip(columns, row, strict=True)}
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
            return await asyncio.wait_for(_run(), timeout=timeout_seconds + 2.0)
        except QueryExecutionError:
            raise
        except Exception as exc:
            raise QueryExecutionError(f"PostgreSQL query execution failed: {exc}") from exc

    async def close(self) -> None:
        """Dispose the async engine pool."""
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
