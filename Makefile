SHELL := /bin/bash
COMPOSE := docker compose

.PHONY: up down logs restart test lint migrate psql clean

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f

restart:
	$(COMPOSE) restart

test:
	$(COMPOSE) exec -T backend uv run pytest -v

lint:
	$(COMPOSE) exec -T backend uv run ruff check .
	$(COMPOSE) exec -T frontend npm run lint

migrate:
	$(COMPOSE) exec -T backend uv run alembic upgrade head

psql:
	@set -a && source .env && set +a && $(COMPOSE) exec postgres psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"

clean:
	$(COMPOSE) down -v --remove-orphans
