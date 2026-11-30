# ContextIQ

ContextIQ is a Universal Context-Aware Enterprise Intelligence Platform: database-agnostic, metadata-agnostic, and MCP-enabled. Users ask business questions in chat, and the system answers with verifiable evidence (sources, owner, lineage, SQL, confidence, warnings) rather than guessing.

## Prerequisites

- Windows 11 + WSL2 (Ubuntu 24.04) with project files on the Linux filesystem (`~/projects/contextiq`)
- Docker Engine + Docker Compose v2 (`docker compose`)
- Python 3.12 + `uv` (for host-side backend commands, optional when using Docker)
- Node.js 20+ LTS + `npm` (for host-side frontend commands, optional when using Docker)

## Quick Start

1. Copy the example environment file and set strong local passwords + a Fernet `SECRETS_ENCRYPTION_KEY`:
   ```bash
   cp .env.example .env
   python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
2. Start all services (ContextIQ DB, demo PostgreSQL, demo MySQL 8.4, FastAPI backend, Next.js frontend):
   ```bash
   make up
   ```
3. Run database migrations, seed both demo databases, and register them via the API:
   ```bash
   make migrate
   make seed-demo
   make register-demo
   ```
4. Open the status page at `http://localhost:3000` and inspect API docs at `http://localhost:8000/docs`.

## Service Ports

| Service | Host Port | URL / Connection |
| --- | --- | --- |
| Frontend (Next.js) | `3000` | `http://localhost:3000` |
| Backend (FastAPI) | `8000` | `http://localhost:8000` |
| ContextIQ PostgreSQL 16 | `5433` | `postgresql://contextiq:<password>@localhost:5433/contextiq` |
| Demo PostgreSQL 16 | `5434` | `postgresql://contextiq_ro:<password>@localhost:5434/demo_ecommerce` |
| Demo MySQL 8.4 | `3307` | `mysql://contextiq_ro:<password>@localhost:3307/core` |

## Make Targets

- `make up` — Build and start all containers in detached mode (`docker compose up -d --build`)
- `make down` — Stop and remove containers
- `make logs` — Tail logs from all services
- `make restart` — Restart running services
- `make migrate` — Run `alembic upgrade head` inside the backend container
- `make seed-demo` — Deterministically seed `raw`, `core`, and `analytics` in both demo DBs and create `contextiq_ro`
- `make register-demo` — Register both demo DBs through `POST /api/v1/data-sources` and test connectivity
- `make test` — Run unit & non-integration `pytest` suite inside the backend container
- `make test-integration` — Run parametrized PostgreSQL + MySQL integration tests (`-m integration`)
- `make lint` — Run backend `ruff` and frontend `eslint` checks inside containers
- `make psql` — Open an interactive `psql` shell in `contextiq-db`
- `make clean` — Stop containers and remove volumes

## Memory Budget

| Service | Memory Limit | CPU Limit |
| --- | --- | --- |
| `postgres` | `512m` | `1.0` |
| `demo-pg` | `256m` | `0.5` |
| `demo-mysql` | `512m` | `1.0` |
| `backend` | `512m` | `1.0` |
| `frontend` | `1g` | `1.5` |
| **Total** | **2,816m (2.75 GiB)** | **5.0** |

## Documentation

- [Frozen Architecture Decisions](docs/decisions/ADR-0001-frozen-architecture.md)
- [Database Adapter Framework & Demo ERD](docs/architecture/database-adapters.md)
- [Local Development Setup](docs/setup/local-dev.md)

## Troubleshooting (WSL2 / Docker)

- **Port mapping:** ContextIQ PostgreSQL uses host port `5433`, demo PostgreSQL uses `5434`, and demo MySQL uses `3307` so none clash with local host databases. Inside containers, services connect via `postgres:5432`, `demo-pg:5432`, and `demo-mysql:3306`.
- **File watching / slow mounts:** Keep the repository inside `~/projects/contextiq` on the WSL2 ext4 filesystem, never `/mnt/c`.
- **Stale container dependencies:** After updating `backend/pyproject.toml` or `frontend/package.json`, run `make up` to rebuild and sync dependencies.
