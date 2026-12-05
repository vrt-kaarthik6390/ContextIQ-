# ContextIQ 5–7 Minute Demo Script & Viva Q&A

## Pre-Demo Verification (`make demo`)
1. Run `make demo` from the repository root (brings up stack, runs migrations, seeds Postgres & MySQL demo databases, governance semantics, and `docs-demo/`, registers sources, and syncs CECG).
2. Open `http://localhost:3000/login` (or `http://localhost:8080/login` when running `docker-compose.prod.yml`).

---

## Live Demo Flow (6 Minutes)

### Minute 0:00–1:00 — Architecture & System Connections (`/connections`)
- Sign in as `admin` (check `.env` `DEV_ADMIN_PASSWORD`). Note JWT is held in an `httpOnly` BFF cookie (`contextiq_token`).
- Open **Connections**: point out `demo-postgres` (`postgres://demo-pg:5432/demo_ecommerce`) and `demo-mysql` (`mysql://demo-mysql:3306/core`), both using `contextiq_ro` read-only users with explicit capability badges (`SELECT`, `EXPLAIN`, `schema`, `fk_discovery`, `views`), zero stored secrets exposed, and live CECG entity counts.

### Minute 1:00–2:00 — Approved Definition & Deterministic Confidence (`/chat`)
- Ask: `"What is Average Order Value?"`
- Highlight live LangGraph SSE node streaming (`classify_intent -> retrieve_context -> evaluate_evidence -> generate_response`).
- Expand **ConfidenceMeter**: explain weighted components (**Authority**, **Freshness**, **Agreement**, **Coverage**, **Validation**) computed in code—not guessed by the LLM.
- Click a source badge -> inspect **EvidenceDrawer** -> click **Audit & Provenance**.

### Minute 2:00–3:00 — Conflicting Definitions Safety Guard (`/chat` -> `/governance`)
- Ask: `"What is total Revenue in Q2 2026?"`
- Point out `status: conflicting`: ContextIQ refuses to silently generate Revenue SQL because `Revenue (Net)` and `Revenue (Gross)` share active standing with an OPEN governance conflict.
- Switch to **Governance** (`/governance`) to inspect all open conflicts side-by-side (`missing_owner`, `deprecated_referenced`, `stale_source`, `conflicting_definition`).

### Minute 3:00–4:00 — Multi-Dialect Safe SQL Engine (`PostgreSQL` vs `MySQL 8.4`)
- In **Chat**, set dialect dropdown to **PostgreSQL** and ask: `"Show the top 10 countries by total number of orders from core.orders joined with core.customers."`
- Show Shiki SQL viewer (`POSTGRES`, `Read-Only SELECT`, `AST Validated`), `ResultsTable`, and formula-safe **Download CSV**.
- Switch dialect dropdown to **MySQL 8.4** and ask: `"How many active products exist in core.products?"` — show dialect adaptation (`is_active = 1` vs `TRUE` / backtick awareness) and live execution against `demo-mysql`.

### Minute 4:00–5:00 — Catalog & Interactive React Flow Lineage (`/explore` -> `/lineage/[id]`)
- Open **Explorer**, filter `fct_orders`, click **Lineage**.
- Toggle **Upstream** / **Downstream** and depth (`1–6` hops), inspecting `raw.raw_orders -> core.orders / core.order_items -> analytics.fct_orders -> metrics`.

### Minute 5:00–6:00 — RBAC, PII Masking/Blocking & Append-Only Audit (`/admin/audit`)
- Show `List customer emails from analytics.dim_customers.` as `admin` (default masked `e***@example.com`, amber `PII masked` badges).
- Sign out (`Out`), sign in as `viewer`: show **Audit & Access** nav is gone (`/admin/audit` returns `403`), and `viewer` is hard-blocked on PII `email` selection or `core.customers` (`sql_blocked` denied).
- Sign back in as `admin` -> open **Audit & Access** (`/admin/audit`) showing real-time `sql_executed`, `pii_access`, and `sql_blocked` records.
- Summarize Phase 11 evaluation highlights from [`docs/architecture/evaluation-report.md`](architecture/evaluation-report.md) (once live evaluation completes).

---

## 10 Likely Interview / Viva Questions & Concise Answers

1. **Why store the context graph in PostgreSQL instead of Neo4j?**
   See [ADR-0003](decisions/ADR-0003-postgresql-cecg-over-neo4j.md): avoids ~1.5 GiB JVM memory overhead, keeps graph + governance approvals ACID-consistent, and recursive CTEs serve 4-hop queries in ~15 ms at current catalog scale.
2. **Why not let the LLM output a confidence score?**
   See [ADR-0005](decisions/ADR-0005-deterministic-confidence.md): LLM probabilities aren't calibrated against stale schemas or open governance conflicts; our weighted formula guarantees monotonicity and auditability.
3. **How do you prevent SQL injection or accidental writes from LLM-generated queries?**
   Four defense layers: (1) DB adapters connect using `contextiq_ro` read-only users (`SELECT` only), (2) SQLGlot AST validator blocks non-`Select`, stacked queries, comments/hints, system schemas, and dangerous UDFs (verified via 2,500 Hypothesis fuzz cases), (3) `LIMIT` clamping + query timeouts, (4) server-side PII blocking/masking.
4. **Why is MCP wrapped in a fallback adapter instead of used everywhere directly?**
   See [ADR-0004](decisions/ADR-0004-mcp-with-native-fallback.md): MCP servers can fail or lack tools; `FallbackMetadataAdapter` automatically fails over to native REST/GraphQL or `LocalRegistryAdapter` and tracks exact `retrieval_path` provenance.
5. **How does your Hybrid RAG beat plain vector search?**
   ChromaDB `BAAI/bge-small-en-v1.5` vector retrieval misses structured foreign-key joins, owners, and governance conflict flags; Hybrid RRF fuses vector matches with CECG structural/governance neighbors (`+20.0pp` measured recall uplift on the 25-query metadata benchmark).
6. **How do you prevent prompt injection inside retrieved enterprise documents?**
   `sanitize_retrieved_text` neutralizes instruction overrides/system tags and escapes closing delimiters inside `<retrieved_evidence_data>` blocks; `extract_and_verify_claims` strips fabricated `[source:...]` IDs; `sql_validator` rejects any unauthorized table/verb even if injected.
7. **How is the frontend session secured without leaking JWTs to XSS?**
   Next.js BFF route handlers (`/api/auth/*`, `/api/bff/*`) store the FastAPI JWT exclusively in an `httpOnly`, `SameSite=Lax` cookie; browser JS never touches `localStorage` or `Authorization` headers.
8. **How are free-tier Gemini API rate limits handled?**
   Every LLM call flows through `RateLimiter` honoring `RPM`, HTTP `429` + `Retry-After`, on-disk response caching, a rule-based intent router fast path, and `LLM_MAX_CALLS_PER_QUESTION=4` hard cap.
9. **What happens when governance metrics conflict (like Net vs Gross Revenue)?**
   Conflict detection preserves competing definitions with `OPEN` status rather than auto-overwriting; LangGraph's `evaluate_evidence` detects open conflicts on queried metrics and surfaces ambiguity instead of silently generating wrong SQL.
10. **What are the current known limitations of ContextIQ v1.0.0?**
    Postgres and MySQL are live-tested while warehouse/NoSQL/Purview/Collibra adapters are planned extension points; local CPU embeddings (`bge-small-en-v1.5`) add cold-start latency (~15s); multi-tenant organization isolation and Redis caching are future roadmap items.
