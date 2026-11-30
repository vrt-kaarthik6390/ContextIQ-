# ContextIQ

ContextIQ is a Universal Context-Aware Enterprise Intelligence Platform: database-agnostic, metadata-agnostic, and MCP-enabled. Users ask business questions in chat, and the system answers with verifiable evidence (sources, owner, lineage, SQL, confidence, warnings) rather than guessing.

## Prerequisites

- Windows 11 + WSL2 (Ubuntu 24.04) with project files on the Linux filesystem (`~/projects/contextiq`)
- Docker Engine + Docker Compose v2 (`docker compose`)
- Python 3.12 + `uv` (for host-side backend commands, optional when using Docker)
- Node.js 20+ LTS + `npm` (for host-side frontend commands, optional when using Docker)

## Quick Start

1. Copy the example environment file and set a local PostgreSQL password:
   ```bash
   cp .env.example .env
   ```
2. Start all services (PostgreSQL, FastAPI backend, Next.js frontend):
   ```bash
   make up
   ```
3. Run the initial database migration:
   ```bash
   make migrate
   ```
4. Open the status page at `http://localhost:3000` and verify API docs at `http://localhost:8000/docs`.

## Service Ports

| Service | Host Port | URL / Connection |
| --- | --- | --- |
| Frontend (Next.js) | `3000` | `http://localhost:3000` |
| Backend (FastAPI) | `8000` | `http://localhost:8000` |
| PostgreSQL 16 | `5433` | `postgresql://contextiq:<password>@localhost:5433/contextiq` |

## Make Targets

- `make up` — Build and start all containers in detached mode (`docker compose up -d --build`)
- `make down` — Stop and remove containers
- `make logs` — Tail logs from all services
- `make restart` — Restart running services
- `make test` — Run backend `pytest` suite inside the backend container
- `make lint` — Run backend `ruff` and frontend `eslint` checks inside containers
- `make migrate` — Run `alembic upgrade head` inside the backend container
- `make psql` — Open an interactive `psql` shell in `contextiq-db`
- `make clean` — Stop containers and remove volumes (`postgres_data`, cached `.venv`/`node_modules` volumes)

## Memory Budget (Phase 0)

| Service | Memory Limit | CPU Limit |
| --- | --- | --- |
| `postgres` | `512m` | `1.0` |
| `backend` | `512m` | `1.0` |
| `frontend` | `1g` | `1.5` |
| **Total** | **2048m (2.0 GiB)** | **3.5** |

## Troubleshooting (WSL2 / Docker)

- **Port 5432 vs 5433:** PostgreSQL maps host port `5433` to container port `5432` to avoid conflicting with any host PostgreSQL instance. Inside Docker containers, `DATABASE_URL` uses `postgres:5432`; from the WSL host, connect to `localhost:5433`.
- **File watching / slow mounts:** Keep the repository inside `~/projects/contextiq` on the WSL2 ext4 filesystem, never `/mnt/c`.
- **Stale container dependencies:** After updating `backend/pyproject.toml` or `frontend/package.json`, run `make up` (or `docker compose build --no-cache`) to refresh the named dependency volumes.
