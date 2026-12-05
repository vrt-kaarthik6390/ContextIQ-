# ADR-0003: Canonical Enterprise Context Graph in PostgreSQL Before Neo4j

- **Status:** Accepted
- **Date:** 2026-12-06

## Context
Enterprise lineage and governance require multi-hop traversals (`upstream` / `downstream` across raw -> core -> analytics -> metrics -> dashboards) alongside transactional consistency, provenance tracking, and freshness timestamps.

## Decision
Store the Canonical Enterprise Context Graph (CECG) in PostgreSQL (`cg_entities`, `cg_relationships`, `cg_provenance`, `cg_sync_runs`) queried via parameterized recursive CTEs rather than introducing Neo4j.

## Rationale & Tradeoffs
- **Operational simplicity & RAM budget:** Running a JVM-backed Neo4j container consumes ~1–2 GiB RAM alongside OpenMetadata/Elasticsearch, blowing past our 10 GiB WSL2 budget. PostgreSQL is already required for relational metadata, LangGraph checkpoints, and audit logs.
- **Transactional integrity:** Syncing schemas, governance approvals, and conflict status stays ACID within single database transactions.
- **Measured traversal latency:** On the current enterprise scale (`897` entities, `951` relationships), recursive CTE 4-hop lineage queries consistently complete in ~14–19 ms (observed in live browser & API measurements).
- **Reversibility:** Should enterprise scale grow past hundreds of thousands of high-fanout edges where recursive CTE latency degrades measurably, `cg_entities` and `cg_relationships` behind `ContextGraphRepository` can be synced to a dedicated graph store cleanly.
