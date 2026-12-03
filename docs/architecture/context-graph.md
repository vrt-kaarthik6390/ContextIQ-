# Canonical Enterprise Context Graph (CECG)

## Overview

Phase 4 introduces the **Canonical Enterprise Context Graph (CECG)** in PostgreSQL under
`backend/app/context_graph/`. Following ContextIQ's frozen architecture decisions, the graph is
modeled natively in PostgreSQL (`pg_trgm` + `JSONB` + recursive `WITH RECURSIVE` CTEs) rather than
introducing Neo4j.

The CECG unifies physical database schemas discovered by Phase 1 database adapters with enterprise
catalog semantics (owners, glossary terms, tags/policies, domains, and lineage) harvested through
Phase 2/3 metadata providers (native APIs or MCP with automatic fallback).

---

## Relational Schema & ERD

```mermaid
erDiagram
    cg_entities ||--o{ cg_relationships : "source_id"
    cg_entities ||--o{ cg_relationships : "target_id"
    cg_entities ||--o{ cg_provenance : "object_kind = entity"
    cg_relationships ||--o{ cg_provenance : "object_kind = relationship"

    cg_entities {
        uuid id PK
        varchar32 type
        varchar255 name
        varchar512 qualified_name
        text description
        varchar32 status
        jsonb attributes
        varchar550 canonical_key UK
        timestamptz last_synced_at
        int stale_after_seconds
        timestamptz created_at
        timestamptz updated_at
        timestamptz last_seen_at
    }

    cg_relationships {
        uuid id PK
        uuid source_id FK
        uuid target_id FK
        varchar32 type
        jsonb attributes
        boolean inferred
        float confidence
        timestamptz created_at
        timestamptz updated_at
        timestamptz last_seen_at
    }

    cg_provenance {
        uuid id PK
        varchar16 object_kind
        uuid object_id
        varchar64 provider
        varchar512 provider_asset_id
        varchar16 retrieval_path
        timestamptz retrieved_at
        jsonb evidence
        varchar64 raw_hash
        jsonb raw_payload
        timestamptz created_at
    }

    cg_sync_runs {
        uuid id PK
        varchar32 target_kind
        uuid target_id
        varchar120 target_name
        varchar32 status
        int entities_upserted
        int relationships_upserted
        int provenance_added
        int stale_marked
        jsonb errors
        timestamptz started_at
        timestamptz finished_at
        float duration_ms
    }
```

### Indexes

- `cg_entities`:
  - Unique `canonical_key`
  - Composite `ix_cg_entities_type_name(type, name)`
  - GIN trigram indexes (`pg_trgm`) on `qualified_name` (`ix_cg_entities_qualified_name_trgm`) and
    `name` (`ix_cg_entities_name_trgm`)
- `cg_relationships`:
  - Unique `uq_cg_rel_source_target_type(source_id, target_id, type)`
  - `ix_cg_rel_source_type(source_id, type)`, `ix_cg_rel_target_type(target_id, type)`,
    `ix_cg_rel_type(type)`
- `cg_provenance`:
  - `ix_cg_prov_object(object_kind, object_id)`
  - `ix_cg_prov_dedup(object_kind, object_id, provider, raw_hash)`
  - `ix_cg_prov_provider_retrieved(provider, retrieved_at)`

---

## Entity & Relationship Catalog

### Entity Types (`cg_entities.type`)

| Type | Canonical Key Example | Meaning |
| --- | --- | --- |
| `database` | `database:demo_ecommerce` | Physical database / catalog container |
| `schema` | `schema:core` | Schema or logical database namespace |
| `dataset` | `dataset:core.customers` | Table, view, or materialized view |
| `column` | `column:core.customers.email` | Column / schema field belonging to a dataset |
| `business_metric` | `business_metric:analytics.arr` | Business KPI or metric definition |
| `glossary_term` | `glossary_term:business glossary.active user` | Governed business glossary concept |
| `owner` | `owner:analytics team` | Team or user stewarding an asset |
| `dashboard` | `dashboard:exec_kpi_board` | BI dashboard consuming datasets/metrics |
| `transformation` | `transformation:dbt.fct_orders` | SQL/ETL transformation artifact |
| `domain` | `domain:commerce` | Organizational data domain |
| `policy` | `policy:pii.sensitive` | Classification tag or governance policy |
| `document` | `document:runbook_billing` | Supporting narrative documentation |

### Relationship Types & Edge Direction (`cg_relationships.type`)

All lineage and dependency edges use a **consistent dependent -> upstream dependency convention**:

| Type | `source_id` | `target_id` | Semantics |
| --- | --- | --- | --- |
| `CONTAINS` | Parent (`database`/`schema`/`dataset`) | Child (`schema`/`dataset`/`column`) | Structural hierarchy |
| `STORED_IN` | `dataset` | `database` | Physical database placement |
| `DERIVED_FROM` | Downstream `dataset` | Upstream `dataset` | Data lineage / view SQL dependency |
| `COMPUTED_FROM` | `business_metric` | `dataset` or `business_metric` | Metric calculation source |
| `DEFINED_BY` | `dataset` or `business_metric` | `glossary_term` | Business term association |
| `OWNED_BY` | Asset (`dataset`, `metric`, etc.) | `owner` | Stewardship / ownership |
| `USED_IN` | Downstream `dashboard` | Upstream `dataset` / `business_metric` | BI consumption |
| `TAGGED_WITH` | `dataset` / `column` | `policy` | PII or governance classification |
| `GOVERNED_BY` | Asset / `domain` | `policy` | Explicit policy rule link |
| `RELATES_TO` | Asset | `domain` or peer entity | Domain or semantic association |
| `REFERENCES` | Child FK `dataset`/`column` | Parent PK `dataset`/`column` | Declared or inferred foreign key |

Because `DERIVED_FROM`, `COMPUTED_FROM`, `REFERENCES`, and `USED_IN` all point from dependent ->
dependency:
- **Upstream traversal** follows `r.source_id = cte.node_id` -> `r.target_id`.
- **Downstream traversal** follows `r.target_id = cte.node_id` -> `r.source_id`.

---

## Entity Resolution & Non-Lossy Merge Rules

### Canonical Key Convergence

`make_canonical_key(entity_type, qualified_name)` delegates dataset/view normalization to
`normalize_qualified_name()` (Phase 2):

- PostgreSQL adapter (`core.customers`) -> `dataset:core.customers`
- MySQL adapter (`core.customers`) -> `dataset:core.customers`
- OpenMetadata (`demo_pg.demo_ecommerce.core.customers`) -> `dataset:core.customers`
- DataHub URN (`urn:li:dataset:(urn:li:dataPlatform:postgres,demo_ecommerce.core.customers,PROD)`) -> `dataset:core.customers`
- LocalRegistry (`core.customers`) -> `dataset:core.customers`

All five sources resolve to **one `cg_entities` row** while attaching independent rows in
`cg_provenance`.

### Non-Lossy Description Merge

Descriptions are merged according to explicit source precedence (`merge_description`):

1. `openmetadata` (`100`)
2. `datahub` (`95`)
3. `local_registry` (`90`)
4. `document` (`80`)
5. `postgres_adapter` / `mysql_adapter` (`50`)
6. Other (`40`)

No lower-priority description is discarded: every non-empty description is recorded by provider in
`cg_entities.attributes["description_sources"]` alongside `description_winner_provider`.

### Relationship Confidence Merge

When both a static view/FK heuristic (`inferred=True`, e.g., `sqlglot_view_parse` at `0.9`) and a
curated catalog edge (`inferred=False`, `confidence=1.0`) describe the same `(source_id, target_id,
type)`, updating preserves `inferred = existing.inferred AND incoming.inferred` and
`confidence = max(existing.confidence, incoming.confidence)`, keeping provenance from both sources.

---

## Multi-Source Provenance & Deduplication

Every entity and relationship upsert computes a deterministic SHA-256 `raw_hash` over canonical
JSON of its `raw_payload`. `cg_provenance` enforces batch and query-level deduplication on
`(object_kind, object_id, provider, raw_hash)`. Re-running an unchanged sync therefore adds **0**
duplicate provenance rows (`idempotent`).

Oversized provider payloads (> 8,192 bytes) are bounded via `cap_raw_payload()`, preserving summary
identifiers and `_truncated = True` + `_original_bytes`.

Each provenance row explicitly records `retrieval_path` (`native` or `mcp`), allowing downstream
agents and auditors to distinguish native API fetches from MCP tool invocations.

---

## Freshness & Stale Marking

- Each entity tracks `last_synced_at`, `last_seen_at`, `stale_after_seconds` (default `86400`), and
  `status` (`active | stale | removed`).
- During a full data-source sync (`sync_data_source`), scoped `dataset` and `column` entities bound to
  that data source that did not appear in the latest scan are removed from that source's
  `attributes["data_sources"]` list; when no active source remains, `status` transitions to `stale`
  (never hard-deleted). Re-appearance restores `status = 'active'`.
- `GET /api/v1/context/freshness` computes active vs. stale counts (including TTL expiry) and
  per-provider latest `retrieved_at` timestamps.

---

## Multi-Hop Recursive Lineage & Cycle Guard

`traverse_lineage()` runs a parameterized PostgreSQL `WITH RECURSIVE` query:

- Cycle guard: `NOT (next_col = ANY(c.visited))` on accumulated `uuid[]` paths.
- Hard safety depth cap: `HARD_MAX_DEPTH = 10` (requests > 10 are clamped to 10; result set capped
  at 2,000 rows).
- Path reconstruction accumulates `rel_ids`, `rel_types`, `rel_sources`, `rel_targets`, `rel_inferred`,
  and `rel_confidence` arrays inside the CTE, followed by 2 bulk ORM/SQL lookups for node details and
  edge provenance.

---

## API Reference (`/api/v1/context`)

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/context/entities` | Search entities (`q`, `type`, `status`, `limit`, `offset`) |
| `GET` | `/api/v1/context/entities/{id}` | Entity detail with full `provenance` list |
| `GET` | `/api/v1/context/entities/{id}/neighbors` | 1-hop neighbors filtered by `direction` and `rel_types` |
| `GET` | `/api/v1/context/lineage/{id}` | Multi-hop recursive CTE `upstream`/`downstream` lineage |
| `GET` | `/api/v1/context/impact/{id}` | Downstream impact grouped by datasets, metrics, dashboards |
| `POST` | `/api/v1/context/sync` | Sync target `data_source_id`, `metadata_provider_id`, or all |
| `GET` | `/api/v1/context/sync-runs` | Audit log of sync executions |
| `GET` | `/api/v1/context/freshness` | Entity freshness and per-provider sync report |

---

## When Would Neo4j (or a Dedicated Graph Engine) Be Justified?

PostgreSQL is the right store today because enterprise context graphs for typical organizations hold
10k–250k assets with bounded 1–10 hop lineage queries, and co-locating graph tables with relational
metadata, JSONB evidence, `pg_trgm` text search, and ACID migrations eliminates operational overhead
and cross-store consistency bugs.

Migrating read-heavy graph traversals to a dedicated graph database (or memory-mapped graph engine)
would only be justified if **two or more** of the following thresholds are consistently exceeded:

1. **Scale**: > 5–10 million active entities or > 50 million fine-grained column/cell-level edges.
2. **Unbounded Deep / Global Algorithms**: Frequent all-shortest-paths, PageRank/centrality,
   community detection, or > 10-hop variable-length pattern matching across densely connected hubs.
3. **Latency SLA**: Multi-hop P99 query latency exceeding 250 ms under concurrent query load after
   PostgreSQL indexing and materialized closure optimizations are exhausted.
