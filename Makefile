SHELL := /bin/bash
COMPOSE := docker compose

.PHONY: up down logs restart test test-integration lint migrate seed-demo register-demo psql clean

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f

restart:
	$(COMPOSE) restart

test:
	$(COMPOSE) exec -T backend uv run pytest -v -m "not integration"

test-integration:
	$(COMPOSE) exec -T backend uv run pytest -v -m "integration"

lint:
	$(COMPOSE) exec -T backend uv run ruff check .
	$(COMPOSE) exec -T frontend npm run lint

migrate:
	$(COMPOSE) exec -T backend uv run alembic upgrade head

seed-demo:
	$(COMPOSE) exec -T backend uv run python /infrastructure/scripts/seed_demo.py

register-demo:
	$(COMPOSE) exec -T backend uv run python /infrastructure/scripts/register_demo.py

psql:
	@set -a && source .env && set +a && $(COMPOSE) exec postgres psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"

clean:
	$(COMPOSE) down -v --remove-orphans
