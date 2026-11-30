"""Shared schema and table extraction logic built on top of DatabaseAdapter."""

from __future__ import annotations

import asyncio

from app.database.base.adapter import DatabaseAdapter
from app.database.base.models import SchemaInfo, TableInfo, TableSchema, ViewDefinition


async def extract_schemas_and_tables(
    adapter: DatabaseAdapter,
    schemas: list[str] | None = None,
    max_concurrency: int = 4,
) -> tuple[list[SchemaInfo], list[TableSchema], list[ViewDefinition], list[str]]:
    """Discover schemas, full table schemas, and view definitions via an adapter."""
    warnings: list[str] = []
    discovered_schemas = await adapter.discover_schemas()
    if schemas:
        requested = set(schemas)
        selected_schemas = [s for s in discovered_schemas if s.name in requested]
    else:
        selected_schemas = discovered_schemas

    selected_names = {s.name for s in selected_schemas}
    all_tables: list[TableInfo] = await adapter.discover_tables()
    filtered_tables = [t for t in all_tables if t.schema_name in selected_names]

    semaphore = asyncio.Semaphore(max_concurrency)

    async def _fetch_table(info: TableInfo) -> TableSchema | None:
        async with semaphore:
            try:
                return await adapter.get_table_schema(info.schema_name, info.name)
            except Exception as exc:
                warnings.append(
                    f"Failed to inspect {info.schema_name}.{info.name}: {type(exc).__name__}"
                )
                return None

    fetched = await asyncio.gather(*(_fetch_table(t) for t in filtered_tables))
    table_schemas = [t for t in fetched if t is not None]

    views: list[ViewDefinition] = []
    if adapter.capabilities.view_definitions:
        all_views = await adapter.get_view_definitions()
        views = [v for v in all_views if v.schema_name in selected_names]

    return selected_schemas, table_schemas, views, warnings
