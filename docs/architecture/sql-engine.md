# Intelligent SQL Engine (Phase 8)

## Overview

ContextIQ's SQL Engine replaces the Phase 7 SQL placeholders with an end-to-end, read-only analytical SQL pipeline across **PostgreSQL 16** and **MySQL 8.4**:

```mermaid
flowchart TD
    V["validate_evidence (needs_sql)"] --> GS["generate_sql: select_data_source + context_builder + governance gate + LLM"]
    GS -->|"ambiguous source / blocked metric"| GR["generate_response (clarify / conflicting / partial)"]
    GS -->|"SQL generated"| VS["validate_sql: SQLGlot AST check + allowlist + LIMIT + EXPLAIN"]
    VS -->|"ok"| EQ["execute_query: bounded read-only adapter tx + audit log"]
    VS -->|"errors & attempts <= 2 & budget left"| GS
    VS -->|"exhausted"| GR
    EQ -->|"ok"| GR["generate_response: full rows to client, stats-only summary to LLM"]
    EQ -->|"runtime error & attempts <= 2 & budget left"| GS
```

---

## Dialect Profiles (`backend/app/database/execution/dialects.py`)

Every database adapter exposes `adapter.dialect`, mapped to a `DialectProfile` used in both generation prompts and SQLGlot validation:

| Property | PostgreSQL (`postgres`) | MySQL (`mysql`) |
| --- | --- | --- |
| Identifier Quoting | Double quotes (`"ident"`) | Backticks (`` `ident` ``) |
| Month Bucketing | `DATE_TRUNC('month', col)::DATE` | `CAST(DATE_FORMAT(col, '%Y-%m-01') AS DATE)` |
| Day Bucketing | `DATE_TRUNC('day', col)::DATE` | `DATE(col)` |
| Integer Division | Cast numerator (`SUM(x)::NUMERIC / NULLIF(COUNT(*), 0)`) | Guard denominator (`NULLIF(..., 0)`) |
| Blacklisted Functions | `pg_sleep`, `pg_read_file`, `pg_ls_dir`, `dblink`, `lo_export`, `current_setting`, `set_config`, `pg_terminate_backend` | `sleep`, `benchmark`, `load_file`, `sys_exec`, `get_lock`, `release_lock`, `master_pos_wait` |
| Blocked Schemas | `pg_catalog`, `pg_toast`, `information_schema` | `mysql`, `performance_schema`, `sys`, `ndbinfo`, `information_schema` |

---

## AST Validation Rules (`backend/app/database/execution/validator.py`)

Validation uses `sqlglot==30.37.0` lexer and AST inspection rather than regex heuristics:

1. **Lexer Comment Guard**: Rejects any `--`, `/* */`, `/*+ ... */` optimizer hints, or `/*!...*/` MySQL conditional executable comments detected in `sqlglot.tokenize`.
2. **Single Statement Only**: Rejects stacked queries cleanly (`len(statements) != 1`).
3. **SELECT / WITH...SELECT Only**: Traverses the entire AST (`tree.walk()`) and rejects `INSERT`, `UPDATE`, `DELETE`, `DROP`, `CREATE`, `ALTER`, `TRUNCATE`, `GRANT`, `REVOKE`, `COMMIT`, `ROLLBACK`, `SET`, `COPY`, `INTO` (`SELECT ... INTO`, `INTO OUTFILE`), `FOR UPDATE`/`FOR SHARE`, or writable CTEs (`WITH x AS (INSERT ...)`).
4. **Function & System Schema Blacklist**: Blocks dangerous side-effect functions and system catalogs.
5. **Schema Allowlist & Column Existence**: Validates every referenced base table and column against the connected source's discovered schema allowlist, auto-qualifying unambiguous unqualified tables (`orders` -> `core.orders`) while validating CTE and derived subquery scopes accurately.
6. **Join Safety & Row Caps**: Rejects `CROSS JOIN` / conditionless joins and injects or clamps `LIMIT <= SQL_MAX_ROWS` (default `1000`).
7. **EXPLAIN Preflight**: Runs `EXPLAIN <normalized_sql>` through the adapter's read-only path before actual execution when enabled (`SQL_EXPLAIN_PREFLIGHT=true`).

---

## Privacy & Metric Governance Design

- **PII Exclusion**: [`context_builder.py`](../../backend/app/agents/sql/context_builder.py) detects PII attributes (`email`, `full_name`, `phone`, `ip_address`) via Phase 5 `classify_column_pii` and omits them from default LLM prompt schemas.
- **No Raw Database Records Sent to LLM**:
  - Low-cardinality value hints are disabled by default (`SQL_ALLOW_LOW_CARDINALITY_VALUES=false`) and never touch PII columns.
  - After execution, [`query_runner.py`](../../backend/app/database/execution/query_runner.py) computes column non-null counts and numeric `min`/`max`/`sum` aggregates locally via `summarize_result_for_llm()`. Full rows go directly to the API client in `AgentResponse.query_result` without ever entering LLM prompts.
- **Metric Governance Gate**: Unapproved (`draft`, `deprecated`) metrics or metrics with open conflicts (e.g., `Revenue`: `Revenue (Gross)` vs `Revenue (Net)`) block silent SQL execution and return `status="conflicting"` or `"partial"` with transparent warnings.
- **Self-Repair Loop**: Validation or database execution errors feed exact error diagnostics (zero raw data) back into `generate_sql` for up to `SQL_MAX_REPAIR_ATTEMPTS` retries (default `2`), respecting `LLM_MAX_CALLS_PER_QUESTION=4`.
