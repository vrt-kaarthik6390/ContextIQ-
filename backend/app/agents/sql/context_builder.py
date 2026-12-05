"""Minimal, privacy-safe SQL context builder grounded in CECG, Governance, and SchemaScan."""

from __future__ import annotations

import re
from collections import deque
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.context_graph.models import CGEntity
from app.core.config import Settings
from app.database.connection.manager import ConnectionManager
from app.database.connection.models import DataSource
from app.database.discovery.scanner import ScanResult, SchemaScanner
from app.database.execution.dialects import (
    DialectProfile,
    adapt_sql_expression,
    get_dialect_profile,
    normalize_dialect_name,
)
from app.governance.models import GovConflict, GovMetric, GovMetricSource, GovOwner
from app.governance.pii import classify_column_pii
from app.security.permissions import ResolvedUserAccess
from app.security.pii import identify_pii_columns

_TOK_RE = re.compile(r"[a-z0-9_]+")
_LOW_CARD_NAMES = frozenset(
    {
        "status",
        "segment",
        "country_code",
        "currency",
        "payment_method",
        "payment_status",
        "event_type",
        "referrer",
    }
)


class SelectedDataSource(BaseModel):
    """Outcome of deterministic data-source selection / disambiguation."""

    data_source_id: UUID | None = None
    data_source_name: str | None = None
    dialect: str | None = None
    ambiguous: bool = False
    clarification_question: str | None = None
    candidate_names: list[str] = Field(default_factory=list)


class MetricSqlGuidance(BaseModel):
    """Resolved governance metric guidance or block reason for SQL generation."""

    metric_id: str | None = None
    name: str
    display_name: str
    approval_status: str
    owner: str | None = None
    formula_text: str
    sql_expression: str | None = None
    adapted_sql_expression: str | None = None
    source_tables: list[str] = Field(default_factory=list)
    blocked: bool = False
    block_status: str | None = None  # "conflicting" | "partial"
    block_reason: str | None = None
    competing_options: list[dict[str, Any]] = Field(default_factory=list)


class SqlContextBundle(BaseModel):
    """Minimal schema, join-path, metric, and governance context passed to generate_sql."""

    data_source_id: UUID
    data_source_name: str
    dialect: str
    dialect_profile_text: str
    schema_allowlist: dict[str, list[str]]
    denied_tables: list[str] = Field(default_factory=list)
    blocked_pii_columns: list[str] = Field(default_factory=list)
    pii_columns: dict[str, str] = Field(default_factory=dict)
    pii_mode: str = "mask"
    break_glass_used: bool = False
    candidate_tables: list[dict[str, Any]] = Field(default_factory=list)
    join_paths: list[str] = Field(default_factory=list)
    pii_columns_excluded: list[str] = Field(default_factory=list)
    categorical_samples: dict[str, list[str]] = Field(default_factory=dict)
    resolved_metric: MetricSqlGuidance | None = None
    stale_warnings: list[str] = Field(default_factory=list)
    prompt_context: str = ""


def _question_tokens(question: str) -> set[str]:
    return {t for t in _TOK_RE.findall(question.lower()) if len(t) >= 2}


def _find_shortest_join_path(
    adj: dict[str, list[tuple[str, str]]],
    start: str,
    goal: str,
    max_hops: int = 3,
) -> list[str] | None:
    """Return shortest sequence of equality join clauses between two `schema.table` nodes."""
    if start == goal:
        return None
    queue: deque[tuple[str, list[str]]] = deque([(start, [])])
    visited = {start}
    while queue:
        cur, path = queue.popleft()
        if len(path) >= max_hops:
            continue
        for nxt, edge_sql in adj.get(cur, []):
            new_path = [*path, edge_sql]
            if nxt == goal:
                return new_path
            if nxt not in visited:
                visited.add(nxt)
                queue.append((nxt, new_path))
    return None


async def _ensure_scan_result(
    ds: DataSource,
    *,
    connection_manager: ConnectionManager,
    scan_cache: dict[UUID, Any],
    on_adapter_call: Any | None = None,
) -> ScanResult:
    """Return cached ScanResult or run a read-only schema scan cleanly."""
    cached = scan_cache.get(ds.id)
    if isinstance(cached, ScanResult):
        return cached
    if on_adapter_call is not None:
        on_adapter_call()
    adapter = await connection_manager.get_adapter(ds)
    try:
        scanner = SchemaScanner()
        result = await scanner.scan(adapter, data_source_id=ds.id)
        scan_cache[ds.id] = result
        return result
    finally:
        await adapter.close()


async def select_data_source_for_sql(
    session: AsyncSession,
    *,
    question: str,
    user_context: dict[str, Any] | None,
    metadata_evidence: list[dict[str, Any]],
    connection_manager: ConnectionManager,
    scan_cache: dict[UUID, Any],
    on_adapter_call: Any | None = None,
) -> tuple[SelectedDataSource, DataSource | None]:
    """Select target active data source or ask for clarification when multiple match."""
    sources = list(
        (
            await session.scalars(
                select(DataSource).where(DataSource.is_active.is_(True)).order_by(DataSource.name)
            )
        ).all()
    )
    if not sources:
        return (
            SelectedDataSource(
                ambiguous=True,
                clarification_question=(
                    "No active database data sources are registered yet. "
                    "Please register and sync a PostgreSQL or MySQL data source first."
                ),
            ),
            None,
        )

    uctx = user_context or {}
    # 1. Explicit data_source_id or data_source_name in user_context
    explicit_id = uctx.get("data_source_id")
    if explicit_id:
        for ds in sources:
            if str(ds.id) == str(explicit_id):
                return (
                    SelectedDataSource(
                        data_source_id=ds.id,
                        data_source_name=ds.name,
                        dialect=ds.dialect,
                    ),
                    ds,
                )

    explicit_name = str(uctx.get("data_source_name") or "").strip().lower()
    if explicit_name:
        for ds in sources:
            if ds.name.strip().lower() == explicit_name:
                return (
                    SelectedDataSource(
                        data_source_id=ds.id,
                        data_source_name=ds.name,
                        dialect=ds.dialect,
                    ),
                    ds,
                )

    explicit_dialect = str(uctx.get("dialect") or "").strip().lower()
    if explicit_dialect:
        try:
            canon = normalize_dialect_name(explicit_dialect)
            matching = [ds for ds in sources if normalize_dialect_name(ds.dialect) == canon]
            if len(matching) == 1:
                ds = matching[0]
                return (
                    SelectedDataSource(
                        data_source_id=ds.id,
                        data_source_name=ds.name,
                        dialect=ds.dialect,
                    ),
                    ds,
                )
        except ValueError:
            pass

    if len(sources) == 1:
        ds = sources[0]
        return (
            SelectedDataSource(
                data_source_id=ds.id,
                data_source_name=ds.name,
                dialect=ds.dialect,
            ),
            ds,
        )

    # 2. Check question text for explicit data source name or dialect mention
    q_lower = question.lower()
    for ds in sources:
        if ds.name.lower() in q_lower:
            return (
                SelectedDataSource(
                    data_source_id=ds.id,
                    data_source_name=ds.name,
                    dialect=ds.dialect,
                ),
                ds,
            )

    if re.search(r"\b(postgresql|postgres|pg)\b", q_lower):
        pg = [ds for ds in sources if ds.dialect.lower() in ("postgres", "postgresql")]
        if len(pg) == 1:
            return (
                SelectedDataSource(
                    data_source_id=pg[0].id,
                    data_source_name=pg[0].name,
                    dialect=pg[0].dialect,
                ),
                pg[0],
            )
    if re.search(r"\bmysql\b", q_lower):
        my = [ds for ds in sources if ds.dialect.lower() == "mysql"]
        if len(my) == 1:
            return (
                SelectedDataSource(
                    data_source_id=my[0].id,
                    data_source_name=my[0].name,
                    dialect=my[0].dialect,
                ),
                my[0],
            )

    # 3. Infer from graph/schema scans which sources contain referenced tables
    q_tokens = _question_tokens(question)
    referenced_tables: set[str] = set()
    for m in metadata_evidence:
        if m.get("source_type") == "dataset":
            t = str(m.get("title") or "").strip().lower()
            if "." in t:
                referenced_tables.add(t)

    source_table_sets: dict[UUID, set[str]] = {}
    for ds in sources:
        scan = await _ensure_scan_result(
            ds,
            connection_manager=connection_manager,
            scan_cache=scan_cache,
            on_adapter_call=on_adapter_call,
        )
        source_table_sets[ds.id] = {f"{t.schema_name}.{t.table_name}".lower() for t in scan.tables}

    # Check if only one source holds tables matching question tokens or metadata entities
    explicit_in_q = {
        fqn
        for tables in source_table_sets.values()
        for fqn in tables
        if fqn in q_lower or fqn.split(".", 1)[1] in q_tokens
    }
    target_tables = explicit_in_q or referenced_tables
    if target_tables:
        covering = [ds for ds in sources if target_tables.intersection(source_table_sets[ds.id])]
        # Prefer sources covering the highest count of target tables
        if covering:
            best_count = max(
                len(target_tables.intersection(source_table_sets[ds.id])) for ds in covering
            )
            best = [
                ds
                for ds in covering
                if len(target_tables.intersection(source_table_sets[ds.id])) == best_count
            ]
            if len(best) == 1:
                ds = best[0]
                return (
                    SelectedDataSource(
                        data_source_id=ds.id,
                        data_source_name=ds.name,
                        dialect=ds.dialect,
                    ),
                    ds,
                )

    options_str = ", ".join(f"{ds.name} ({ds.dialect})" for ds in sources)
    return (
        SelectedDataSource(
            ambiguous=True,
            candidate_names=[f"{ds.name} ({ds.dialect})" for ds in sources],
            clarification_question=(
                f"Multiple active data sources hold matching tables ({options_str}). "
                "Which data source or dialect should I run this query against?"
            ),
        ),
        None,
    )


async def _resolve_metric_for_sql(
    session: AsyncSession,
    *,
    question: str,
    target_dialect: str,
    conflicts: list[dict[str, Any]],
) -> MetricSqlGuidance | None:
    """Resolve explicit metric in question, blocking on open conflicts or non-approved status."""
    q_lower = question.lower()
    q_norm = " ".join(q_lower.split())

    all_metrics = list((await session.scalars(select(GovMetric))).all())
    if not all_metrics:
        return None

    # Group by normalized_name to detect ambiguous/conflicting definitions (e.g., Revenue)
    matched_by_name: dict[str, list[GovMetric]] = {}
    for m in all_metrics:
        candidates = [m.name.lower(), m.display_name.lower(), m.normalized_name.lower()]
        if any(len(c) >= 4 and re.search(rf"\b{re.escape(c)}\b", q_norm) for c in candidates):
            matched_by_name.setdefault(m.normalized_name, []).append(m)

    if not matched_by_name:
        return None

    # Pick longest matching metric name (e.g. 'daily active users v2' over shorter substring)
    chosen_norm = max(matched_by_name.keys(), key=len)
    group = matched_by_name[chosen_norm]

    # Check DB open conflicts involving this metric name or IDs
    group_ids = {str(m.id) for m in group}
    gov_conflicts = list(
        (
            await session.scalars(
                select(GovConflict).where(
                    GovConflict.status == "open",
                    GovConflict.conflict_type.in_(
                        (
                            "conflicting_definition",
                            "cross_provider_mismatch",
                            "deprecated_referenced",
                        )
                    ),
                )
            )
        ).all()
    )
    relevant_conflicts = [
        c
        for c in gov_conflicts
        if any(
            str(obj.get("id") or "") in group_ids
            or str(obj.get("normalized_name") or "").lower() == chosen_norm
            or str(obj.get("name") or "").lower() == chosen_norm
            for obj in (c.involved_objects or [])
        )
    ]

    if len(group) >= 2 or relevant_conflicts:
        options = [
            {
                "name": m.display_name,
                "status": m.status,
                "formula_text": m.formula_text,
                "sql_expression": m.sql_expression,
                "domain": m.domain,
            }
            for m in group
        ]
        conflict_notes = [c.suggested_resolution for c in relevant_conflicts] or [
            c.get("suggested_resolution") for c in conflicts if c.get("suggested_resolution")
        ]
        reason = (
            f"Metric '{group[0].name}' has an open governance conflict across competing "
            f"definitions ({', '.join(m.display_name for m in group)}). "
            + (" ".join(str(x) for x in conflict_notes[:2]))
        ).strip()
        return MetricSqlGuidance(
            name=group[0].name,
            display_name=group[0].display_name,
            approval_status=group[0].status,
            formula_text=group[0].formula_text,
            sql_expression=group[0].sql_expression,
            blocked=True,
            block_status="conflicting",
            block_reason=reason,
            competing_options=options,
        )

    metric = group[0]
    owner_name: str | None = None
    if metric.owner_id:
        owner = await session.get(GovOwner, metric.owner_id)
        if owner is not None:
            owner_name = owner.display_name or owner.name

    src_rows = list(
        (
            await session.scalars(
                select(GovMetricSource).where(GovMetricSource.metric_id == metric.id)
            )
        ).all()
    )
    src_tables = [s.dataset_qualified_name for s in src_rows]

    if metric.status != "approved":
        return MetricSqlGuidance(
            metric_id=str(metric.id),
            name=metric.name,
            display_name=metric.display_name,
            approval_status=metric.status,
            owner=owner_name,
            formula_text=metric.formula_text,
            sql_expression=metric.sql_expression,
            source_tables=src_tables,
            blocked=True,
            block_status="partial",
            block_reason=(
                f"Metric '{metric.display_name}' has status '{metric.status}' (not approved); "
                "refusing to run unapproved SQL silently."
            ),
        )

    adapted = (
        adapt_sql_expression(
            metric.sql_expression,
            source_dialect=metric.sql_dialect,
            target_dialect=target_dialect,
        )
        if metric.sql_expression
        else None
    )
    return MetricSqlGuidance(
        metric_id=str(metric.id),
        name=metric.name,
        display_name=metric.display_name,
        approval_status=metric.status,
        owner=owner_name,
        formula_text=metric.formula_text,
        sql_expression=metric.sql_expression,
        adapted_sql_expression=adapted,
        source_tables=src_tables,
        blocked=False,
    )


async def build_sql_context(
    session: AsyncSession,
    *,
    question: str,
    data_source: DataSource,
    metadata_evidence: list[dict[str, Any]],
    conflicts: list[dict[str, Any]],
    connection_manager: ConnectionManager,
    scan_cache: dict[UUID, Any],
    settings: Settings,
    on_adapter_call: Any | None = None,
    user_access: ResolvedUserAccess | None = None,
) -> SqlContextBundle:
    """Build minimal schema, FK join-path, PII-safe column, and metric guidance context."""
    profile: DialectProfile = get_dialect_profile(data_source.dialect)
    scan = await _ensure_scan_result(
        data_source,
        connection_manager=connection_manager,
        scan_cache=scan_cache,
        on_adapter_call=on_adapter_call,
    )

    resolved_metric = await _resolve_metric_for_sql(
        session,
        question=question,
        target_dialect=data_source.dialect,
        conflicts=conflicts,
    )

    # Filter allowlist strictly through user_access when provided (RBAC enforcement)
    schema_allowlist: dict[str, list[str]] = {}
    table_by_fqn = {}
    denied_tables: list[str] = list(user_access.denied_tables) if user_access else []
    for tbl in scan.tables:
        fqn = f"{tbl.schema_name}.{tbl.table_name}".lower()
        if user_access is not None and fqn not in user_access.allowed_tables:
            if fqn not in denied_tables:
                denied_tables.append(fqn)
            continue
        all_cols = [c.name.lower() for c in tbl.columns]
        if user_access is not None:
            allowed_cols = set(user_access.allowed_tables.get(fqn, []))
            cols = (
                all_cols
                if "*" in allowed_cols
                else [c for c in all_cols if c in allowed_cols]
            )
        else:
            cols = all_cols
        if cols:
            table_by_fqn[fqn] = tbl
            schema_allowlist[fqn] = cols

    pii_map = (
        dict(user_access.pii_columns)
        if user_access and user_access.pii_columns
        else identify_pii_columns(schema_allowlist)
    )
    pii_mode = user_access.pii_mode if user_access else "mask"
    break_glass_used = bool(user_access.break_glass_used) if user_access else False
    blocked_pii_columns = (
        sorted(
            col_fqn
            for col_fqn in pii_map
            if col_fqn.rsplit(".", 1)[0] in schema_allowlist
        )
        if pii_mode == "block"
        else []
    )

    # Build adjacency graph over FKs & inferred relationships for shortest join paths
    adj: dict[str, list[tuple[str, str]]] = {}
    for fk in scan.relationships:
        src = f"{fk.source_schema}.{fk.source_table}".lower()
        dst = f"{fk.target_schema}.{fk.target_table}".lower()
        clause = f"{src}.{fk.source_column.lower()} = {dst}.{fk.target_column.lower()}"
        adj.setdefault(src, []).append((dst, clause))
        adj.setdefault(dst, []).append((src, clause))

    # Check CECG dataset entities for freshness/stale warnings & descriptions
    cg_datasets = list(
        (await session.scalars(select(CGEntity).where(CGEntity.type == "dataset"))).all()
    )
    cg_by_qname = {e.qualified_name.lower(): e for e in cg_datasets}

    # Score candidate tables based on question tokens, metadata hits, and metric sources
    q_tokens = _question_tokens(question)
    meta_titles = {str(m.get("title") or "").lower() for m in metadata_evidence}
    metric_tables = set(resolved_metric.source_tables) if resolved_metric else set()

    scored_tables: list[tuple[float, str]] = []
    for fqn, tbl in table_by_fqn.items():
        score = 0.0
        short = tbl.table_name.lower()
        # Prefer curated analytics & core tables over raw landing tables unless raw requested
        if tbl.schema_name == "core":
            score += 0.5
        elif tbl.schema_name == "analytics":
            score += 0.45
        elif tbl.schema_name == "raw" and "raw" not in q_tokens:
            score -= 0.4

        if fqn in question.lower() or short in q_tokens:
            score += 4.0
        for tok in q_tokens:
            if len(tok) >= 3 and tok in short:
                score += 2.0
            elif len(tok) >= 4 and tok in (tbl.description or "").lower():
                score += 1.0
            for col in tbl.columns:
                if len(tok) >= 4 and tok in col.name.lower():
                    score += 0.6
                    break
        if fqn in meta_titles:
            score += 2.5
        if fqn in metric_tables:
            score += 5.0
        scored_tables.append((score, fqn))

    scored_tables.sort(key=lambda pair: (-pair[0], pair[1]))
    top_fqns = [fqn for _, fqn in scored_tables[:6]]

    # Include immediate 1-hop FK targets of top 3 tables so joins work out-of-the-box
    expanded_fqns = list(top_fqns)
    for fqn in top_fqns[:3]:
        for neighbor, _ in adj.get(fqn, []):
            if (
                neighbor in table_by_fqn
                and neighbor not in expanded_fqns
                and len(expanded_fqns) < 8
            ):
                expanded_fqns.append(neighbor)

    pii_excluded: list[str] = []
    stale_warnings: list[str] = []
    candidate_tables_out: list[dict[str, Any]] = []
    low_card_cols_to_sample: list[tuple[str, str]] = []

    for fqn in expanded_fqns:
        tbl = table_by_fqn[fqn]
        cg_ent = cg_by_qname.get(fqn)
        if cg_ent is not None and cg_ent.is_stale:
            stale_warnings.append(f"Source dataset '{fqn}' is marked stale or past TTL.")

        safe_cols: list[dict[str, Any]] = []
        for col in tbl.columns:
            col_fqn = f"{fqn}.{col.name.lower()}"
            if classify_column_pii(col.name, col_fqn) is not None:
                pii_excluded.append(col_fqn)
                continue
            safe_cols.append(
                {
                    "name": col.name,
                    "type": col.normalized_type,
                    "vendor_type": col.data_type,
                    "is_pk": col.is_pk,
                    "description": col.description,
                }
            )
            if (
                settings.SQL_ALLOW_LOW_CARDINALITY_VALUES
                and col.normalized_type == "string"
                and col.name.lower() in _LOW_CARD_NAMES
                and len(low_card_cols_to_sample) < 4
            ):
                low_card_cols_to_sample.append((fqn, col.name.lower()))

        candidate_tables_out.append(
            {
                "table": fqn,
                "kind": tbl.kind,
                "description": tbl.description or (cg_ent.description if cg_ent else None),
                "columns": safe_cols,
            }
        )

    # Compute shortest join paths between distinct pairs in expanded_fqns
    join_paths: list[str] = []
    seen_joins: set[str] = set()
    for i, src in enumerate(expanded_fqns):
        for dst in expanded_fqns[i + 1 :]:
            path = _find_shortest_join_path(adj, src, dst, max_hops=2)
            if path:
                joined = " -> ".join(path)
                if joined not in seen_joins:
                    seen_joins.add(joined)
                    join_paths.append(joined)

    # Optional low-cardinality distinct values ONLY when setting explicitly enabled & non-PII
    categorical_samples: dict[str, list[str]] = {}
    if settings.SQL_ALLOW_LOW_CARDINALITY_VALUES and low_card_cols_to_sample:
        if on_adapter_call is not None:
            on_adapter_call()
        adapter = await connection_manager.get_adapter(data_source)
        try:
            cap = max(1, settings.SQL_LOW_CARDINALITY_MAX_VALUES)
            for fqn, col_name in low_card_cols_to_sample:
                try:
                    res = await adapter.execute_query(
                        f"SELECT DISTINCT {col_name} FROM {fqn} "
                        f"WHERE {col_name} IS NOT NULL ORDER BY 1 LIMIT {cap}",
                        max_rows=cap,
                        timeout_seconds=5.0,
                    )
                    categorical_samples[f"{fqn}.{col_name}"] = [
                        str(r[col_name]) for r in res.rows if r.get(col_name) is not None
                    ]
                except Exception:
                    continue
        finally:
            await adapter.close()

    # Render concise prompt context (NEVER raw DB rows or PII values)
    lines: list[str] = [profile.to_prompt_instructions(), "", "Candidate Tables & Safe Columns:"]
    for t_info in candidate_tables_out:
        desc = f" — {t_info['description']}" if t_info.get("description") else ""
        col_str = ", ".join(
            f"{c['name']} ({c['type']}{', PK' if c['is_pk'] else ''})" for c in t_info["columns"]
        )
        lines.append(f"- {t_info['table']} [{t_info['kind']}]{desc}: {col_str}")

    if pii_excluded:
        lines.append(
            "\nExcluded PII columns (do NOT select or filter raw values unless essential): "
            + ", ".join(pii_excluded)
        )
    if join_paths:
        lines.append("\nDiscovered FK Join Paths:")
        lines.extend(f"- {jp}" for jp in join_paths[:8])
    if resolved_metric and not resolved_metric.blocked:
        lines.append(
            f"\nAuthoritative Approved Metric ({resolved_metric.display_name}):\n"
            f"- Formula: {resolved_metric.formula_text}\n"
            f"- Dialect SQL Hint: "
            f"{resolved_metric.adapted_sql_expression or resolved_metric.sql_expression}\n"
            f"- Preferred Source Tables: {', '.join(resolved_metric.source_tables)}"
        )
    if categorical_samples:
        lines.append("\nAllowed Low-Cardinality Values:")
        for k, vals in categorical_samples.items():
            lines.append(f"- {k}: {', '.join(vals)}")

    return SqlContextBundle(
        data_source_id=data_source.id,
        data_source_name=data_source.name,
        dialect=profile.adapter_dialect,
        dialect_profile_text=profile.to_prompt_instructions(),
        schema_allowlist=schema_allowlist,
        denied_tables=sorted(set(denied_tables)),
        blocked_pii_columns=blocked_pii_columns,
        pii_columns=pii_map,
        pii_mode=pii_mode,
        break_glass_used=break_glass_used,
        candidate_tables=candidate_tables_out,
        join_paths=join_paths[:8],
        pii_columns_excluded=pii_excluded,
        categorical_samples=categorical_samples,
        resolved_metric=resolved_metric,
        stale_warnings=stale_warnings,
        prompt_context="\n".join(lines),
    )
