"""Orchestrated full schema scan producing an in-memory ScanResult."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel

from app.database.base.adapter import DatabaseAdapter
from app.database.base.capabilities import DatabaseCapabilities
from app.database.base.models import ForeignKey, SchemaInfo, TableSchema, ViewDefinition
from app.database.discovery.relationship_extractor import extract_relationships
from app.database.discovery.schema_extractor import extract_schemas_and_tables


class ScanResult(BaseModel):
    """Complete metadata snapshot produced by scanning a data source."""

    data_source_id: UUID | None = None
    dialect: str
    capabilities: DatabaseCapabilities
    schemas: list[SchemaInfo]
    tables: list[TableSchema]
    views: list[ViewDefinition]
    relationships: list[ForeignKey]
    warnings: list[str]
    elapsed_ms: float
    scanned_at: datetime


class SchemaScanner:
    """Orchestrates schema, table, view, and relationship discovery for an adapter."""

    async def scan(
        self,
        adapter: DatabaseAdapter,
        data_source_id: UUID | None = None,
        schemas: list[str] | None = None,
    ) -> ScanResult:
        """Scan a data source and return normalized metadata with timing and warnings."""
        start = time.perf_counter()
        discovered_schemas, tables, views, warnings = await extract_schemas_and_tables(
            adapter=adapter,
            schemas=schemas,
        )
        relationships = await extract_relationships(adapter=adapter, tables=tables)

        # Attach inferred relationships per table alongside declared FKs
        inferred_by_table: dict[tuple[str, str], list[ForeignKey]] = {}
        for rel in relationships:
            if rel.inferred:
                inferred_by_table.setdefault((rel.source_schema, rel.source_table), []).append(rel)
        for tbl in tables:
            extra = inferred_by_table.get((tbl.schema_name, tbl.table_name), [])
            if extra:
                tbl.foreign_keys.extend(extra)

        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        return ScanResult(
            data_source_id=data_source_id,
            dialect=adapter.dialect,
            capabilities=adapter.capabilities,
            schemas=discovered_schemas,
            tables=tables,
            views=views,
            relationships=relationships,
            warnings=warnings,
            elapsed_ms=elapsed_ms,
            scanned_at=datetime.now(UTC),
        )
