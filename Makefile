SHELL := /bin/bash
COMPOSE := docker compose
OM_COMPOSE := docker compose -f docker-compose.openmetadata.yml

.PHONY: up down logs restart test test-integration lint migrate seed-demo register-demo seed-semantics seed-docs psql clean om-up om-down om-logs om-seed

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

seed-semantics:
	$(COMPOSE) exec -T backend uv run python /infrastructure/scripts/seed_semantics.py

seed-docs:
	$(COMPOSE) exec -T backend uv run python /infrastructure/scripts/seed_docs.py

psql:
	@set -a && source .env && set +a && $(COMPOSE) exec postgres psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"

clean:
	$(COMPOSE) down -v --remove-orphans

om-up:
	@docker network inspect contextiq-net >/dev/null 2>&1 || docker network create contextiq-net
	$(OM_COMPOSE) up -d

om-down:
	$(OM_COMPOSE) down

om-logs:
	$(OM_COMPOSE) logs -f

om-seed:
	infrastructure/openmetadata/.venv/bin/python infrastructure/scripts/setup_openmetadata_demo.py
