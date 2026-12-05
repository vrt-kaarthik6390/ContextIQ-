# ContextIQ

ContextIQ is a Universal Context-Aware Enterprise Intelligence Platform: database-agnostic, metadata-agnostic, and MCP-enabled. Users ask business questions in chat, and the system answers with verifiable evidence (sources, owner, lineage, SQL, deterministic confidence, warnings) rather than guessing.

## Architecture

```mermaid
flowchart LR
  User["User Browser<br/>Next.js 16 + React Flow + TanStack"] -->|httpOnly Cookie + SSE| Proxy["Nginx Proxy / Next.js BFF"]
  Proxy -->|JWT + X-Request-ID| API["FastAPI Backend"]
  API --> Sec["RBAC, PII Masking & Append-Only Audit"]
  API --> Graph["LangGraph Agent Workflow"]
  Graph --> RAG["Hybrid RAG (ChromaDB + CECG RRF)"]
  Graph --> Gov["Governance (Deterministic Confidence + Conflicts)"]
  Graph --> SQL["SQLGlot Dialect Validator & Read-Only Runner"]
  Sync["CECG Sync Pipeline"] --> DB["Database Adapters (Postgres / MySQL)"]
  Sync --> Meta["Metadata Adapters (OpenMetadata / DataHub / LocalRegistry)"]
  Sync --> CECG[("PostgreSQL CECG<br/>(Recursive CTE Lineage)")]
  Graph --> LLM["Provider-Agnostic LLM Layer (Gemini / OpenAI-Compatible)"]
```

## Key Features

- **Database- & Metadata-Agnostic Adapters:** Unified interfaces with explicit capabilities declarations; live-tested on PostgreSQL, MySQL 8.4, OpenMetadata, and zero-catalog `LocalRegistry`.
- **Canonical Enterprise Context Graph (CECG):** Stored natively in PostgreSQL (`cg_entities`, `cg_relationships`, `cg_provenance`) with multi-hop recursive CTE lineage (`~15 ms` 4-hop traversal) and freshness tracking.
- **Business Semantics & Conflict Governance:** Authoritative glossary terms, metrics, approval status, sensitivity policies, and explicit open conflict surfacing (never silently overriding competing active definitions).
- **Hybrid RAG + Provider-Agnostic LLM Layer:** Reciprocal Rank Fusion (RRF) combining CECG structural/governance graph matches with `BAAI/bge-small-en-v1.5` ChromaDB vector retrieval; Gemini API (free-tier rate-limited & cached) by default, plus `openai_compatible` config support for OpenAI, xAI Grok, Groq, OpenRouter, and Ollama.
- **Dialect-Aware Safe SQL Engine:** SQLGlot AST validation (`SELECT`-only, allowlist, LIMIT enforcement, stacked/comment/system-schema blocking), read-only DB users, self-repair loop, and server-side PII masking/blocking.
- **Explainability, RBAC & Audit:** Deterministic weighted confidence breakdown, persisted claim-to-evidence provenance, `httpOnly` BFF cookie auth, and PostgreSQL trigger-protected append-only `audit_log`.
- **Interactive UI:** Next.js App Router chat with live SSE streaming, Shiki SQL highlighting, virtualized TanStack results + formula-safe CSV export, React Flow multi-hop lineage explorer, governance console, and admin audit viewer.

## Screenshots

| Intelligence Chat & SQL Results | Interactive React Flow Lineage |
| --- | --- |
| ![Intelligence Chat](docs/setup/screenshots/chat.png) | ![Lineage Graph](docs/setup/screenshots/lineage.png) |

| Catalog Explorer | Governance Conflicts |
| --- | --- |
| ![Catalog Explorer](docs/setup/screenshots/explore.png) | ![Governance](docs/setup/screenshots/governance.png) |

## Support Matrix

_Honest support status reflecting only what is verified by automated tests and live runs in this repository:_

| Integration | Category | Status | What Is Covered |
| --- | --- | --- | --- |
| **PostgreSQL 16** (`asyncpg` / `psycopg`) | Database & CECG | **live-tested** | Schema/FK/view discovery, EXPLAIN, read-only `SELECT` execution, SQLGlot dialect rules, recursive CTE graph, live demo DB & CI |
| **MySQL 8.4** (`asyncmy`) | Database | **live-tested** | Schema/FK/view discovery, EXPLAIN, read-only `SELECT` execution, SQLGlot `mysql` dialect rules, cross-dialect portability checks |
| **OpenMetadata** (`2.1.1`) | Metadata Catalog | **live-tested** | Asset/owner/tag/glossary/lineage sync via REST API + optional MCP tool transport (`docker-compose.openmetadata.yml`) |
| **LocalRegistry** (built-in) | Metadata Catalog | **live-tested** | Zero-external-catalog fallback with owners, metrics, glossary terms, approvals, and sensitivity policies |
| **DataHub** | Metadata Catalog | **fixture-tested** | GraphQL client, normalizers, lineage mapping, and `FallbackMetadataAdapter` verified against recorded DataHub fixtures |
| **MCP (`mcp` SDK)** | Transport | **live / mock tested** | Client lifecycle, deny-by-default tool permissions, automatic native fallback; unit + mock + integration suites |
| **Google Gemini API** (`google-genai`) | LLM Provider | **live-tested** | Rate-limited `GeminiClient` with native JSON schema structured output, retry/backoff, and disk response cache |
| **OpenAI-Compatible** (`openai` SDK) | LLM Provider | **unit / config tested** | Base-URL configurable adapter for OpenAI, xAI Grok, Groq, OpenRouter, and Ollama |
| **Snowflake, BigQuery, SQL Server, Redshift, Databricks, Oracle, MongoDB** | Database Adapters | **planned** | Adapter base interfaces & extension points exist; concrete adapters not yet implemented or tested |
| **Microsoft Purview, Collibra** | Metadata Catalog | **planned** | Metadata adapter base interface & registry extension points exist; concrete adapters not yet implemented or tested |

## Tech Stack

- **Backend:** Python 3.12, FastAPI, LangGraph, SQLAlchemy (async), Alembic, SQLGlot, Pydantic v2, `google-genai`, `sentence-transformers`, `chromadb-client`, `structlog`
- **Frontend:** Next.js 16 (App Router), React 19, TypeScript (strict), Tailwind CSS v4, `@xyflow/react` v13, `@tanstack/react-table` v9, `@tanstack/react-virtual`, `shiki`, `openapi-typescript`, Vitest, Playwright
- **Infrastructure:** Docker Compose v2, PostgreSQL 16, MySQL 8.4, ChromaDB, Nginx reverse proxy (production compose), GitHub Actions CI

## Prerequisites

- Windows 11 + WSL2 (`Ubuntu 24.04`) with files under `~/projects/contextiq` on the Linux filesystem (never `/mnt/c`)
- Docker Engine + Docker Compose v2 (`docker compose`)
- Python 3.12 + `uv` and Node.js 22 LTS + `npm` (for optional non-container tooling)

## Quick Start & One-Command Demo

1. Copy the environment file and set local passwords, your Gemini API key (`GEMINI_API_KEY`), and a Fernet `SECRETS_ENCRYPTION_KEY` *(to run offline without an API key, set `E2E_FAKE_LLM=true` in `.env`)*:
   ```bash
   cp .env.example .env
   python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
2. Launch the full pre-seeded demo environment in one command:
   ```bash
   make demo
   ```
   `make demo` brings up the core containers, runs `alembic upgrade head`, seeds `raw`/`core`/`analytics` in both demo Postgres and MySQL, registers read-only connections, seeds business semantics & conflicts, ingests `docs-demo/`, syncs CECG, and prints the login URLs.
3. Open `http://localhost:3000/login` and sign in as `admin`, `analyst`, or `viewer` using the `DEV_*_PASSWORD` values in your `.env`.
4. *(Optional)* Start OpenMetadata `2.1.1` on `contextiq-net` (`http://localhost:8585`), add `OPENMETADATA_JWT_TOKEN` to `.env`, and ingest metadata:
   ```bash
   make om-up
   make om-seed
   ```

## Production Compose Packaging

For hardened single-port production deployment (`APP_ENV=production`, multi-stage non-root backend & standalone Next.js containers, no bind mounts, disabled `/docs` & `/openapi.json`, explicit `migrate` container, and Nginx reverse proxy on port `8080`):

```bash
docker compose -f docker-compose.prod.yml up -d --build
# Optional overlay for synthetic demo databases:
docker compose -f docker-compose.prod.yml -f docker-compose.demo.yml up -d --build
```

## Service Ports

| Service | Host Port | URL / Connection |
| --- | --- | --- |
| Frontend (Next.js dev) / Prod Proxy | `3000` / `8080` | `http://localhost:3000` / `http://localhost:8080` |
| Backend (FastAPI) | `8000` | `http://localhost:8000` (`/health`, `/metrics`, dev `/docs`) |
| ChromaDB | `8001` | `http://localhost:8001` |
| ContextIQ PostgreSQL 16 | `5433` | `postgresql://contextiq:<password>@localhost:5433/contextiq` |
| Demo PostgreSQL 16 | `5434` | `postgresql://contextiq_ro:<password>@localhost:5434/demo_ecommerce` |
| Demo MySQL 8.4 | `3307` | `mysql://contextiq_ro:<password>@localhost:3307/core` |
| OpenMetadata UI / API *(optional)* | `8585` | `http://localhost:8585` |

## Make Targets

- `make demo` — One-command stack startup, migrations, seed data/semantics/docs, source registration, and CECG sync
- `make up` / `make down` / `make restart` / `make logs` — Manage core dev containers
- `make test` — Run backend offline unit & security `pytest` suite (`-m "not integration"`)
- `make test-integration` — Run live container integration suite (`-m integration`)
- `make test-frontend` — Run TypeScript type check + Vitest component suite
- `make test-e2e` — Run Playwright E2E smoke suite against `backend` with `E2E_FAKE_LLM=true`
- `make test-all` — Run all non-paid backend (`not live_llm and not requires_openmetadata`) and frontend checks
- `make test-live` — Run opt-in `@pytest.mark.live_llm` checks against Gemini
- `make coverage` — Generate backend (`pytest --cov=app`) and frontend (`vitest --coverage`) reports
- `make lint` — Run backend `ruff` and frontend `eslint`
- `make gen-api` — Regenerate `frontend/openapi.json` and `frontend/src/lib/api/schema.d.ts`

## Memory Budget

| Compose File | Services Included | Total Memory Limit |
| --- | --- | --- |
| `docker-compose.yml` (dev) | `postgres`, `demo-pg`, `demo-mysql`, `chromadb`, `backend`, `frontend` | `3,840m` (`3.75 GiB`) |
| `docker-compose.prod.yml` | `postgres`, `chromadb`, `migrate`, `backend`, `frontend`, `proxy` | `2,880m` (`2.81 GiB` steady state `2,624m`) |
| `docker-compose.openmetadata.yml` *(optional)* | `om-postgres`, `om-elasticsearch`, `openmetadata-server` | `3,328m` (`3.25 GiB`) |

## Documentation Index

- [Demo Script & Viva Q&A](docs/DEMO_SCRIPT.md)
- [User Guide & Frontend Walkthrough](docs/setup/user-guide.md)
- [Local Development Setup](docs/setup/local-dev.md)
- [System Architecture Overview](docs/architecture/overview.md)
- [API Reference & Curl Examples](docs/api/README.md)
- [Security Audit, Fuzzing & Dependency Scans](docs/architecture/security-audit.md)
- **ADRs:** [Frozen Architecture](docs/decisions/ADR-0001-frozen-architecture.md) · [Gemini LLM](docs/decisions/ADR-0002-default-llm-gemini.md) · [PostgreSQL CECG](docs/decisions/ADR-0003-postgresql-cecg-over-neo4j.md) · [MCP Fallback](docs/decisions/ADR-0004-mcp-with-native-fallback.md) · [Deterministic Confidence](docs/decisions/ADR-0005-deterministic-confidence.md)
- **Subsystem Architecture:** [DB Adapters](docs/architecture/database-adapters.md) · [Metadata Adapters](docs/architecture/metadata-adapters.md) · [MCP](docs/architecture/mcp.md) · [Context Graph](docs/architecture/context-graph.md) · [Governance](docs/architecture/governance.md) · [Hybrid RAG](docs/architecture/rag.md) · [LangGraph Agent](docs/architecture/agent.md) · [SQL Engine](docs/architecture/sql-engine.md) · [Confidence & Provenance](docs/architecture/confidence.md) · [Security](docs/architecture/security.md)

## Known Limitations & Next Steps

- **Live warehouse / NoSQL adapters:** Snowflake, BigQuery, SQL Server, Redshift, Databricks, Oracle, MongoDB, Purview, and Collibra are extension interfaces only; only PostgreSQL, MySQL, OpenMetadata, DataHub (fixtures), and LocalRegistry are tested today.
- **Cold-start local embeddings:** Loading `BAAI/bge-small-en-v1.5` on CPU takes ~15–20 seconds at backend startup.
- **Single-tenant scope & in-process rate limits:** Multi-tenant org isolation and Redis-backed distributed rate limiting/response caching remain future scaling steps; Neo4j is deferred per ADR-0003 unless graph fan-out measurements require it.

## License

`TODO`: Choose and add a `LICENSE` file (for example Apache-2.0 or MIT) prior to public distribution.
