# Phase 0: Foundation & Infrastructure

Phase 0 establishes the running monorepo baseline:

- **PostgreSQL 16 (`contextiq-db`)**: Persistent named volume `postgres_data`, host port `5433 -> 5432`, healthcheck via `pg_isready`, memory limit `512m`.
- **FastAPI Backend (`contextiq-backend`)**: Python 3.12 + `uv`, `pydantic-settings` config, `structlog` structured logging, ASGI `X-Request-ID` middleware, async SQLAlchemy + `asyncpg`, Alembic async migrations, `/health` and `/health/db` endpoints (`/api/v1` and root), memory limit `512m`.
- **Next.js Frontend (`contextiq-frontend`)**: App Router + TypeScript + Tailwind CSS + ESLint, single status page querying `NEXT_PUBLIC_API_URL` (`/health` and `/health/db`), memory limit `1g`.
