"""Declared and heuristic foreign-key relationship extraction."""

from __future__ import annotations

from app.database.base.adapter import DatabaseAdapter
from app.database.base.models import ForeignKey, TableSchema


def _candidate_table_stems(column_name: str) -> list[str]:
    """Derive plausible target table names from a *_id foreign key column."""
    if not column_name.endswith("_id") or len(column_name) <= 3:
        return []
    stem = column_name[:-3].lower()
    stems = [stem, f"{stem}s"]
    if stem.endswith("y") and len(stem) > 1:
        stems.append(f"{stem[:-1]}ies")
    return stems


def infer_relationships(
    tables: list[TableSchema],
    declared_fks: list[ForeignKey],
) -> list[ForeignKey]:
    """Infer likely foreign keys from *_id columns pointing at single-column PKs."""
    declared_edges = {(fk.source_schema, fk.source_table, fk.source_column) for fk in declared_fks}
    single_pk_tables = [t for t in tables if len(t.primary_keys) == 1]

    inferred: list[ForeignKey] = []
    seen_inferred: set[tuple[str, str, str, str, str, str]] = set()

    for source in tables:
        for col in source.columns:
            if col.is_pk:
                continue
            edge_key = (source.schema_name, source.table_name, col.name)
            if edge_key in declared_edges:
                continue

            stems = _candidate_table_stems(col.name)
            if not stems:
                continue

            prefixed_stems = (
                {f"dim_{s}" for s in stems}
                | {f"fct_{s}" for s in stems}
                | {f"fact_{s}" for s in stems}
            )

            for target in single_pk_tables:
                target_pk = target.primary_keys[0]
                if (
                    target.schema_name == source.schema_name
                    and target.table_name == source.table_name
                    and target_pk == col.name
                ):
                    continue

                target_name_lower = target.table_name.lower()
                if target_name_lower in stems:
                    confidence = 0.9 if target_pk == col.name else 0.75
                elif target_name_lower in prefixed_stems and target_pk == col.name:
                    confidence = 0.7
                else:
                    continue

                dedup_key = (
                    source.schema_name,
                    source.table_name,
                    col.name,
                    target.schema_name,
                    target.table_name,
                    target_pk,
                )
                if dedup_key in seen_inferred:
                    continue
                seen_inferred.add(dedup_key)

                inferred.append(
                    ForeignKey(
                        constraint_name=None,
                        source_schema=source.schema_name,
                        source_table=source.table_name,
                        source_column=col.name,
                        target_schema=target.schema_name,
                        target_table=target.table_name,
                        target_column=target_pk,
                        inferred=True,
                        confidence=confidence,
                    )
                )

    return inferred


async def extract_relationships(
    adapter: DatabaseAdapter,
    tables: list[TableSchema],
) -> list[ForeignKey]:
    """Return declared foreign keys plus heuristic inferred relationships."""
    declared: list[ForeignKey] = []
    if adapter.capabilities.foreign_keys:
        declared = await adapter.get_relationships()
    inferred = infer_relationships(tables=tables, declared_fks=declared)
    return [*declared, *inferred]
