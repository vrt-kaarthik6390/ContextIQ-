# Local Development Setup (WSL2 + Docker Compose)

1. Keep the repository under `~/projects/contextiq` on the WSL2 Linux filesystem.
2. Copy `.env.example` to `.env` and ensure `POSTGRES_PASSWORD` is set.
3. Run `make up` to build and start `postgres`, `backend`, and `frontend`.
4. Run `make migrate` to apply Alembic migrations.
5. Run `make test` and `make lint` to verify tests and linters inside the containers.
