# ContextIQ

ContextIQ is a Universal Context-Aware Enterprise Intelligence Platform: database-agnostic, metadata-agnostic, and MCP-enabled. Users ask business questions in chat, and the system answers with verifiable evidence (sources, owner, lineage, SQL, confidence, warnings) rather than guessing.

## Prerequisites

- Windows 11 + WSL2 (Ubuntu 24.04) with project files on the Linux filesystem (`~/projects/contextiq`)
- Docker Engine + Docker Compose v2 (`docker compose`)
- Python 3.12 + `uv`
- Node.js 20+ LTS + `npm`

## Quick Start

1. Copy the example environment file and populate local passwords + a Fernet `SECRETS_ENCRYPTION_KEY`:
   ```bash
   cp .env.example .env
   python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
2. Start the core stack (ContextIQ DB, demo PostgreSQL, demo MySQL 8.4, FastAPI backend, Next.js frontend):
   ```bash
   make up
   ```
3. Run database migrations, seed both demo databases, and register them via the API:
   ```bash
   make migrate
   make seed-demo
   make register-demo
   ```
4. *(Optional)* Start OpenMetadata `2.1.1` on the shared `contextiq-net` network (`http://localhost:8585`), generate the `ingestion-bot` JWT token in the UI into `.env` (`OPENMETADATA_JWT_TOKEN`), and seed demo metadata:
   ```bash
   make om-up
   make om-seed
   ```
5. Open the web UI at `http://localhost:3000` (sign in at `http://localhost:3000/login`) and inspect API docs at `http://localhost:8000/docs`.

## Service Ports

| Service | Host Port | URL / Connection |
| --- | --- | --- |
| Frontend (Next.js) | `3000` | `http://localhost:3000` |
| Backend (FastAPI) | `8000` | `http://localhost:8000` |
| ChromaDB | `8001` | `http://localhost:8001` |
| ContextIQ PostgreSQL 16 | `5433` | `postgresql://contextiq:<password>@localhost:5433/contextiq` |
| Demo PostgreSQL 16 | `5434` | `postgresql://contextiq_ro:<password>@localhost:5434/demo_ecommerce` |
| Demo MySQL 8.4 | `3307` | `mysql://contextiq_ro:<password>@localhost:3307/core` |
| OpenMetadata UI / API *(optional)* | `8585` | `http://localhost:8585` |
| OpenMetadata Admin / Health *(optional)* | `8586` | `http://localhost:8586/healthcheck` |

## Make Targets

### Core Stack & Testing
- `make up` — Build and start core containers (`docker compose up -d --build`)
- `make down` — Stop and remove core containers
- `make logs` — Tail core service logs
- `make restart` — Restart core services
- `make migrate` — Run `alembic upgrade head` inside `backend`
- `make seed-demo` — Seed `raw`, `core`, and `analytics` in both demo DBs with `contextiq_ro`
- `make register-demo` — Register both demo DBs through `POST /api/v1/data-sources`
- `make seed-semantics` — Seed demo business metrics, glossary terms, policies, and deliberate conflict cases
- `make seed-docs` — Ingest `docs-demo/` documents into PostgreSQL, ChromaDB, and CECG
- `make test` — Run unit & non-integration `pytest` suite (`-m "not integration"`)
- `make test-integration` — Run live integration suite (`-m integration`)
- `make gen-api` — Export FastAPI `openapi.json` and regenerate typed TypeScript client (`schema.d.ts`)
- `make test-frontend` — Run frontend `tsc --noEmit` and Vitest unit/component tests
- `make test-e2e` — Run Playwright E2E smoke suite against `backend` with `E2E_FAKE_LLM=true`
- `make lint` — Run backend `ruff` and frontend `eslint`
- `make psql` — Open an interactive `psql` shell in `contextiq-db`
- `make clean` — Stop core containers and remove volumes

### Optional OpenMetadata Stack
- `make om-up` — Start OpenMetadata `2.1.1` (`docker-compose.openmetadata.yml`) on `contextiq-net`
- `make om-down` — Stop OpenMetadata containers
- `make om-logs` — Tail OpenMetadata logs
- `make om-seed` — Ingest `demo_pg` metadata + view lineage via standalone `openmetadata-ingestion` CLI and create glossary, owners, and PII tags

## Memory Budget

### Core Stack (`docker-compose.yml`)
| Service | Memory Limit | CPU Limit |
| --- | --- | --- |
| `postgres` | `512m` | `1.0` |
| `demo-pg` | `256m` | `0.5` |
| `demo-mysql` | `512m` | `1.0` |
| `backend` | `1g` | `1.0` |
| `chromadb` | `512m` | `0.75` |
| `frontend` | `1g` | `1.5` |
| **Core Total** | **3,840m (3.75 GiB)** | **5.75** |

### Optional OpenMetadata Stack (`docker-compose.openmetadata.yml`)
| Service | Memory Limit | CPU Limit |
| --- | --- | --- |
| `om-postgres` | `512m` | `0.5` |
| `om-elasticsearch` | `1280m` | `1.0` |
| `openmetadata-server` | `1536m` | `1.5` |
| **OpenMetadata Running Total** | **3,328m (3.25 GiB)** | **3.0** |

## Documentation

- [Frozen Architecture Decisions](docs/decisions/ADR-0001-frozen-architecture.md)
- [Database Adapter Framework & Demo ERD](docs/architecture/database-adapters.md)
- [Metadata Adapter Framework](docs/architecture/metadata-adapters.md)
- [MCP Integration Architecture](docs/architecture/mcp.md)
- [MCP SDK & Server Research Notes](docs/architecture/mcp-research.md)
- [Canonical Enterprise Context Graph (CECG)](docs/architecture/context-graph.md)
- [Business Semantics & Governance](docs/architecture/governance.md)
- [Hybrid RAG & LLM Layer](docs/architecture/rag.md)
- [Local Development Setup](docs/setup/local-dev.md)
- [LangGraph Enterprise Intelligence Agent](docs/architecture/agent.md)
- [Intelligent SQL Engine](docs/architecture/sql-engine.md)
- [Deterministic Confidence & Provenance](docs/architecture/confidence.md)
- [Security Architecture, RBAC & PII Governance](docs/architecture/security.md)
- [User Guide & Frontend Walkthrough](docs/setup/user-guide.md)

## Troubleshooting (WSL2 / Docker)

- **Port mapping:** ContextIQ PostgreSQL uses `5433`, demo PostgreSQL uses `5434`, demo MySQL uses `3307`, and OpenMetadata PostgreSQL uses `5435` so none clash with host services.
- **File watching / slow mounts:** Keep the repository under `~/projects/contextiq` on the WSL2 ext4 filesystem, never `/mnt/c`.
- **OpenMetadata memory:** Stop OpenMetadata with `make om-down` when working on phases that do not require it (`LocalRegistryAdapter` handles the no-catalog path automatically).
