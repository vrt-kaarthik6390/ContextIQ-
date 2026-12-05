"""AST-based SQLGlot validator enforcing read-only, schema-allowlisted, bounded SQL."""

from __future__ import annotations

from collections.abc import Iterable

import sqlglot
from pydantic import BaseModel, Field
from sqlglot import TokenType, exp
from sqlglot.errors import SqlglotError

from app.database.base.adapter import DatabaseAdapter
from app.database.execution.dialects import DialectProfile, get_dialect_profile


class ValidationResult(BaseModel):
    """Structured outcome returned by SQLGlot AST validation."""

    ok: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    normalized_sql: str | None = None
    dialect: str = "postgres"
    tables_touched: list[str] = Field(default_factory=list)
    columns_touched: list[str] = Field(default_factory=list)
    limit_applied: int | None = None
    explain_ok: bool | None = None


_DISALLOWED_AST_TYPES: tuple[type[exp.Expression], ...] = tuple(
    t
    for name in (
        "Insert",
        "Update",
        "Delete",
        "Drop",
        "Create",
        "Alter",
        "Merge",
        "Grant",
        "Revoke",
        "Commit",
        "Rollback",
        "Set",
        "Command",
        "Into",
        "Lock",
        "Transaction",
        "Analyze",
        "Refresh",
        "Cache",
        "Uncache",
        "Use",
        "Pragma",
        "LoadData",
        "Kill",
        "TruncateTable",
        "Copy",
    )
    if (t := getattr(exp, name, None)) is not None
)


def _normalize_schema_map(
    schema_allowlist: dict[str, Iterable[str]],
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Build normalized `{schema.table: [cols...]}` and `{table_name: [schema.table...]}` maps."""
    norm_tables: dict[str, list[str]] = {}
    by_short_name: dict[str, list[str]] = {}
    for raw_fqn, raw_cols in schema_allowlist.items():
        fqn = raw_fqn.strip().lower()
        cols = [c.strip().lower() for c in raw_cols if c and c.strip()]
        norm_tables[fqn] = list(dict.fromkeys(cols))
        short = fqn.split(".", 1)[-1]
        by_short_name.setdefault(short, [])
        if fqn not in by_short_name[short]:
            by_short_name[short].append(fqn)
    return norm_tables, by_short_name


def _extract_projected_names(select_node: exp.Expression) -> tuple[set[str], bool]:
    """Return output column names of a Select/Union and whether it projects `*`."""
    names: set[str] = set()
    has_star = False
    target_select = select_node.selects[0] if isinstance(select_node, exp.Union) else select_node
    if not isinstance(target_select, exp.Select):
        return names, True
    for proj in target_select.expressions:
        if isinstance(proj, exp.Star):
            has_star = True
        elif isinstance(proj, exp.Alias):
            if proj.alias:
                names.add(proj.alias.lower())
        elif isinstance(proj, exp.Column):
            if isinstance(proj.this, exp.Star):
                has_star = True
            elif proj.name:
                names.add(proj.name.lower())
    return names, has_star


def _resolve_cte_definitions(
    tree: exp.Expression,
) -> dict[str, tuple[set[str], bool, exp.Expression]]:
    """Collect CTE names, projected columns, and inner expressions in root WITH clause."""
    ctes: dict[str, tuple[set[str], bool, exp.Expression]] = {}
    for cte in tree.find_all(exp.CTE):
        alias = (cte.alias_or_name or "").strip().lower()
        if not alias:
            continue
        inner = cte.this
        cols, has_star = _extract_projected_names(inner) if inner is not None else (set(), False)
        explicit_cols = [c.name.lower() for c in (cte.args.get("columns") or []) if c.name]
        if explicit_cols:
            cols.update(explicit_cols)
        if inner is not None:
            ctes[alias] = (cols, has_star, inner)
    return ctes


def _direct_select_aliases(select_node: exp.Select) -> set[str]:
    """Collect SELECT list aliases valid in GROUP BY / HAVING / ORDER BY."""
    aliases: set[str] = set()
    for proj in select_node.expressions:
        if isinstance(proj, exp.Alias) and proj.alias:
            aliases.add(proj.alias.lower())
    return aliases


def _collect_table_refs_for_select(
    select_node: exp.Select,
) -> list[exp.Table]:
    """Collect Table AST nodes belonging directly to this Select (not nested subqueries)."""
    refs: list[exp.Table] = []
    from_clause = select_node.args.get("from_")
    if from_clause is not None and isinstance(from_clause.this, exp.Table):
        refs.append(from_clause.this)
    for join in select_node.args.get("joins") or []:
        if isinstance(join.this, exp.Table):
            refs.append(join.this)
    return refs


def _collect_subquery_sources_for_select(
    select_node: exp.Select,
) -> dict[str, tuple[set[str], bool]]:
    """Collect derived table aliases in FROM/JOIN for a Select."""
    sources: dict[str, tuple[set[str], bool]] = {}
    candidates: list[exp.Expression] = []
    from_clause = select_node.args.get("from_")
    if from_clause is not None and from_clause.this is not None:
        candidates.append(from_clause.this)
    for join in select_node.args.get("joins") or []:
        if join.this is not None:
            candidates.append(join.this)

    for node in candidates:
        if isinstance(node, exp.Subquery) and node.this is not None:
            alias = (node.alias_or_name or "").strip().lower()
            if alias:
                sources[alias] = _extract_projected_names(node.this)
    return sources


def _apply_and_clamp_limit(
    tree: exp.Expression,
    max_rows: int,
    warnings: list[str],
) -> tuple[exp.Expression, int]:
    """Inject LIMIT if absent or clamp existing LIMIT above max_rows."""
    existing_limit = tree.args.get("limit")
    if isinstance(existing_limit, exp.Limit) and existing_limit.expression is not None:
        lit = existing_limit.expression
        if isinstance(lit, exp.Literal) and lit.is_int:
            val = int(lit.this)
            if val <= 0:
                tree.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
                warnings.append(f"Replaced non-positive LIMIT ({val}) with LIMIT {max_rows}.")
                return tree, max_rows
            if val > max_rows:
                tree.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
                warnings.append(f"Clamped LIMIT from {val} to {max_rows}.")
                return tree, max_rows
            return tree, val
        tree.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
        warnings.append(f"Replaced non-literal LIMIT with LIMIT {max_rows}.")
        return tree, max_rows

    if isinstance(tree, (exp.Select, exp.Union)):
        tree = tree.limit(max_rows)
        warnings.append(f"Injected safety LIMIT {max_rows}.")
    return tree, max_rows


def _in_non_where_clause(col_node: exp.Column, select_node: exp.Select) -> bool:
    """Return True when `col_node` appears in GROUP BY, HAVING, ORDER BY, or QUALIFY."""
    cur: exp.Expression | None = col_node.parent
    while cur is not None and cur is not select_node:
        if isinstance(cur, (exp.Group, exp.Having, exp.Order)):
            return True
        cur = cur.parent
    return False


def _owning_select(node: exp.Expression) -> exp.Select | None:
    """Find nearest enclosing exp.Select ancestor."""
    cur = node.parent
    while cur is not None:
        if isinstance(cur, exp.Select):
            return cur
        cur = cur.parent
    return None


def validate_sql(
    sql: str,
    *,
    dialect: str,
    schema_allowlist: dict[str, Iterable[str]],
    max_rows: int = 1000,
    denied_tables: Iterable[str] | None = None,
    blocked_pii_columns: Iterable[str] | None = None,
) -> ValidationResult:
    """Validate SQL strictly via SQLGlot lexer/AST analysis in the target dialect."""
    profile: DialectProfile = get_dialect_profile(dialect)
    raw_sql = (sql or "").strip()
    if not raw_sql:
        return ValidationResult(
            ok=False,
            dialect=profile.adapter_dialect,
            errors=["SQL query must not be empty."],
        )

    errors: list[str] = []
    warnings: list[str] = []

    # 1. Lexer check: reject hints, conditional comments, or inline comment tricks
    try:
        tokens = sqlglot.tokenize(raw_sql, read=profile.sqlglot_dialect)
    except SqlglotError as exc:
        return ValidationResult(
            ok=False,
            dialect=profile.adapter_dialect,
            errors=[f"SQL tokenization error ({profile.adapter_dialect}): {exc}"],
        )

    for tok in tokens:
        if tok.token_type == TokenType.HINT or tok.comments:
            return ValidationResult(
                ok=False,
                dialect=profile.adapter_dialect,
                errors=[
                    "SQL comments and optimizer/conditional hints (`--`, `/* */`, `/*+`, `/*!`) "
                    "are rejected for security."
                ],
            )

    # 2. Parse check: single statement only
    try:
        parsed = sqlglot.parse(raw_sql, read=profile.sqlglot_dialect)
    except SqlglotError as exc:
        return ValidationResult(
            ok=False,
            dialect=profile.adapter_dialect,
            errors=[f"SQL syntax error ({profile.adapter_dialect}): {exc}"],
        )

    statements = [s for s in parsed if s is not None]
    if len(statements) != 1:
        return ValidationResult(
            ok=False,
            dialect=profile.adapter_dialect,
            errors=[f"Exactly one SQL statement is permitted (found {len(statements)})."],
        )

    tree = statements[0]

    # 3. Root statement must be SELECT (WITH ... SELECT parses as Select or Union)
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
        return ValidationResult(
            ok=False,
            dialect=profile.adapter_dialect,
            errors=[
                f"Only SELECT / WITH...SELECT queries are permitted; got {type(tree).__name__}."
            ],
        )

    # 4. Deep AST traversal for forbidden nodes, locks, INTO clauses, functions, comments
    for node in tree.walk():
        if getattr(node, "comments", None):
            errors.append("AST comments are rejected for security.")
            break
        if isinstance(node, _DISALLOWED_AST_TYPES):
            errors.append(
                f"Disallowed SQL operation '{type(node).__name__}' detected inside query AST."
            )
            break
        if isinstance(node, exp.Select):
            if node.args.get("into") is not None:
                errors.append("SELECT ... INTO is not permitted.")
                break
            if node.args.get("locks"):
                errors.append("Row locking clauses (FOR UPDATE / FOR SHARE) are not permitted.")
                break
        if isinstance(node, (exp.Func, exp.Anonymous)):
            fn_name = (
                node.name.lower() if isinstance(node, exp.Anonymous) else node.sql_name().lower()
            )
            if fn_name in profile.forbidden_functions:
                errors.append(
                    f"Forbidden database function '{fn_name}' in {profile.adapter_dialect} dialect."
                )
                break

    # 5. Unbounded CROSS JOIN / conditionless JOIN check
    for join in tree.find_all(exp.Join):
        kind = (join.kind or "").upper()
        has_cond = join.args.get("on") is not None or join.args.get("using") is not None
        if kind == "CROSS":
            errors.append("CROSS JOIN is disallowed to prevent unbounded cartesian products.")
            break
        if not has_cond and kind != "NATURAL":
            errors.append("Unbounded JOIN without ON or USING clause is disallowed.")
            break

    if errors:
        return ValidationResult(
            ok=False,
            dialect=profile.adapter_dialect,
            errors=errors,
            warnings=warnings,
        )

    # 6. Allowlist & existence validation for tables and columns + schema qualification
    norm_tables, by_short_name = _normalize_schema_map(schema_allowlist)
    denied_fqns = {t.strip().lower() for t in (denied_tables or ()) if t and t.strip()}
    denied_short = {t.split(".", 1)[-1] for t in denied_fqns}
    blocked_pii_set = {c.strip().lower() for c in (blocked_pii_columns or ()) if c and c.strip()}
    cte_map = _resolve_cte_definitions(tree)
    tables_touched: list[str] = []
    columns_touched: list[str] = []

    # First pass over all exp.Table nodes to enforce allowlist & qualify schemas
    table_resolution: dict[int, str] = {}
    for tbl in tree.find_all(exp.Table):
        schema_part = tbl.db.strip().lower() if tbl.db else ""
        table_part = tbl.name.strip().lower() if tbl.name else ""
        catalog_part = tbl.catalog.strip().lower() if tbl.catalog else ""

        if catalog_part:
            errors.append(f"Three-part catalog reference '{tbl.sql()}' is outside allowed schemas.")
            continue

        if schema_part in profile.forbidden_schemas:
            errors.append(f"Access to system schema '{schema_part}' is forbidden.")
            continue

        if not schema_part and table_part in cte_map:
            # Valid reference to CTE defined in WITH clause
            continue

        if schema_part:
            fqn = f"{schema_part}.{table_part}"
            if fqn in denied_fqns:
                errors.append(
                    f"Access denied: current role cannot access table '{fqn}'."
                )
                continue
            if fqn not in norm_tables:
                errors.append(
                    f"Table '{fqn}' does not exist in accessible schema allowlist. "
                    f"Available tables: {', '.join(sorted(norm_tables)[:15])}"
                )
                continue
            table_resolution[id(tbl)] = fqn
            if fqn not in tables_touched:
                tables_touched.append(fqn)
        else:
            candidates = by_short_name.get(table_part, [])
            if len(candidates) == 1:
                fqn = candidates[0]
                if fqn in denied_fqns:
                    errors.append(
                        f"Access denied: current role cannot access table '{fqn}'."
                    )
                    continue
                matched_schema = fqn.split(".", 1)[0]
                tbl.set("db", exp.to_identifier(matched_schema))
                table_resolution[id(tbl)] = fqn
                if fqn not in tables_touched:
                    tables_touched.append(fqn)
                warnings.append(f"Auto-qualified table '{table_part}' as '{fqn}'.")
            elif len(candidates) > 1:
                errors.append(
                    f"Table '{table_part}' is ambiguous across schemas: {', '.join(candidates)}. "
                    "Use schema.table qualification."
                )
            elif table_part in denied_short:
                errors.append(
                    f"Access denied: your role does not have permission to access "
                    f"table '{table_part}'."
                )
            else:
                errors.append(
                    f"Unqualified table '{table_part}' not found in accessible schemas. "
                    f"Available tables: {', '.join(sorted(norm_tables)[:15])}"
                )

    if errors:
        return ValidationResult(
            ok=False,
            dialect=profile.adapter_dialect,
            errors=errors,
            warnings=warnings,
            tables_touched=tables_touched,
        )

    # Build scope maps per Select node for column validation
    select_nodes = list(tree.find_all(exp.Select))
    select_scope_base: dict[int, dict[str, str]] = {}
    select_scope_derived: dict[int, dict[str, tuple[set[str], bool]]] = {}

    for sel in select_nodes:
        base_map: dict[str, str] = {}
        derived_map: dict[str, tuple[set[str], bool]] = _collect_subquery_sources_for_select(sel)
        for tbl in _collect_table_refs_for_select(sel):
            alias_or_name = (tbl.alias_or_name or tbl.name or "").strip().lower()
            t_name = (tbl.name or "").strip().lower()
            if id(tbl) in table_resolution:
                fqn = table_resolution[id(tbl)]
                if alias_or_name:
                    base_map[alias_or_name] = fqn
                if tbl.db:
                    base_map[fqn] = fqn
            elif not tbl.db and t_name in cte_map:
                cte_cols, has_star, _inner = cte_map[t_name]
                derived_map[alias_or_name or t_name] = (cte_cols, has_star)
        select_scope_base[id(sel)] = base_map
        select_scope_derived[id(sel)] = derived_map

    # Walk all columns and verify against resolved tables / CTEs / aliases
    for col in tree.find_all(exp.Column):
        if isinstance(col.this, exp.Star):
            continue
        col_name = (col.name or "").strip().lower()
        if not col_name:
            continue

        sel = _owning_select(col)
        if sel is None:
            continue

        # Traverse current Select and outer parent Select scopes (correlated subqueries)
        scopes: list[exp.Select] = []
        cur_sel: exp.Select | None = sel
        while cur_sel is not None:
            scopes.append(cur_sel)
            cur_sel = _owning_select(cur_sel)

        qualifier = (col.table or "").strip().lower()
        db_qual = (col.db or "").strip().lower()

        if qualifier:
            full_qual = f"{db_qual}.{qualifier}" if db_qual else qualifier
            matched_fqn: str | None = None
            matched_derived: tuple[set[str], bool] | None = None
            for sc in scopes:
                bmap = select_scope_base.get(id(sc), {})
                dmap = select_scope_derived.get(id(sc), {})
                if full_qual in bmap:
                    matched_fqn = bmap[full_qual]
                    break
                if qualifier in bmap:
                    matched_fqn = bmap[qualifier]
                    break
                if qualifier in dmap:
                    matched_derived = dmap[qualifier]
                    break

            if matched_fqn is not None:
                avail = norm_tables.get(matched_fqn, [])
                if col_name not in avail:
                    errors.append(
                        f"Column '{col_name}' does not exist on table '{matched_fqn}'. "
                        f"Available columns: {', '.join(avail)}"
                    )
                else:
                    touched = f"{matched_fqn}.{col_name}"
                    if touched not in columns_touched:
                        columns_touched.append(touched)
            elif matched_derived is not None:
                d_cols, has_star = matched_derived
                if not has_star and col_name not in d_cols:
                    errors.append(
                        f"Column '{col_name}' is not projected by derived source '{qualifier}'. "
                        f"Available: {', '.join(sorted(d_cols))}"
                    )
            else:
                errors.append(
                    f"Unknown table or alias '{full_qual}' referenced by column '{col.sql()}'."
                )
        else:
            # Unqualified column
            if _in_non_where_clause(col, sel) and col_name in _direct_select_aliases(sel):
                continue

            found_in_bases: list[str] = []
            found_in_derived = False
            all_scope_bases: list[str] = []

            for idx, sc in enumerate(scopes):
                bmap = select_scope_base.get(id(sc), {})
                dmap = select_scope_derived.get(id(sc), {})
                unique_fqns = list(dict.fromkeys(bmap.values()))
                if idx == 0:
                    all_scope_bases.extend(unique_fqns)
                for fqn in unique_fqns:
                    if col_name in norm_tables.get(fqn, []) and fqn not in found_in_bases:
                        found_in_bases.append(fqn)
                for d_cols, has_star in dmap.values():
                    if has_star or col_name in d_cols:
                        found_in_derived = True
                if found_in_bases or found_in_derived:
                    break

            # Only require explicit match when scope actually references tables/CTEs
            if found_in_bases:
                if len(found_in_bases) > 1 and len(all_scope_bases) > 1:
                    errors.append(
                        f"Ambiguous unqualified column '{col_name}' appears in multiple joined "
                        f"tables ({', '.join(found_in_bases)}); qualify with table alias."
                    )
                else:
                    touched = f"{found_in_bases[0]}.{col_name}"
                    if touched not in columns_touched:
                        columns_touched.append(touched)
            elif found_in_derived:
                continue
            elif all_scope_bases or select_scope_derived.get(id(sel)):
                avail_hint = ", ".join(
                    f"{t}({', '.join(norm_tables.get(t, [])[:6])})" for t in all_scope_bases[:4]
                )
                errors.append(f"Column '{col_name}' not found in scope tables [{avail_hint}].")

    if blocked_pii_set:
        # Block explicit PII columns AND SELECT * on tables containing blocked PII columns
        for col_fqn in columns_touched:
            if col_fqn in blocked_pii_set:
                errors.append(
                    f"Access denied: current role cannot select or filter PII column '{col_fqn}'."
                )
        for star_node in tree.find_all(exp.Star):
            sel = _owning_select(star_node)
            parent = star_node.parent
            if isinstance(parent, exp.Column) and parent.table:
                qual = parent.table.strip().lower()
                bmap = select_scope_base.get(id(sel), {}) if sel is not None else {}
                target_fqn = bmap.get(qual)
                if target_fqn and any(p.startswith(f"{target_fqn}.") for p in blocked_pii_set):
                    errors.append(
                        f"Access denied: wildcard selection on '{target_fqn}' "
                        "exposes restricted PII."
                    )
            elif isinstance(parent, exp.Select):
                # Unqualified SELECT * touches all base tables in owning Select
                bmap = select_scope_base.get(id(parent), {})
                for target_fqn in set(bmap.values()):
                    if any(p.startswith(f"{target_fqn}.") for p in blocked_pii_set):
                        errors.append(
                            f"Access denied: SELECT * on '{target_fqn}' "
                            "would expose restricted PII."
                        )

    if errors:
        return ValidationResult(
            ok=False,
            dialect=profile.adapter_dialect,
            errors=errors,
            warnings=warnings,
            tables_touched=tables_touched,
            columns_touched=columns_touched,
        )

    # 7. Inject or clamp LIMIT
    tree, applied_limit = _apply_and_clamp_limit(tree, max(1, max_rows), warnings)
    normalized_sql = tree.sql(dialect=profile.sqlglot_dialect, pretty=False)

    return ValidationResult(
        ok=True,
        errors=[],
        warnings=warnings,
        normalized_sql=normalized_sql,
        dialect=profile.adapter_dialect,
        tables_touched=tables_touched,
        columns_touched=columns_touched,
        limit_applied=applied_limit,
    )


async def explain_validate(
    adapter: DatabaseAdapter,
    validation: ValidationResult,
    *,
    timeout_seconds: float = 5.0,
) -> ValidationResult:
    """Run a non-executing EXPLAIN preflight against the target adapter when validated."""
    if not validation.ok or not validation.normalized_sql:
        return validation

    explain_sql = f"EXPLAIN {validation.normalized_sql}"
    try:
        await adapter.execute_query(explain_sql, max_rows=200, timeout_seconds=timeout_seconds)
        return validation.model_copy(update={"explain_ok": True})
    except Exception as exc:
        return validation.model_copy(
            update={
                "ok": False,
                "explain_ok": False,
                "errors": [*validation.errors, f"Database EXPLAIN preflight failed: {exc}"],
            }
        )
