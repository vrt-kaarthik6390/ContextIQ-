SHELL := /bin/bash
COMPOSE := docker compose
OM_COMPOSE := docker compose -f docker-compose.openmetadata.yml

.PHONY: up down logs restart test test-integration test-all test-live test-frontend test-e2e coverage demo lint gen-api migrate seed-demo register-demo seed-semantics seed-docs psql clean om-up om-down om-logs om-seed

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

test-frontend:
	$(COMPOSE) exec -T frontend sh -c "npx tsc --noEmit && npm test"

test-e2e:
	E2E_FAKE_LLM=true $(COMPOSE) up -d --wait backend
	$(COMPOSE) exec -T frontend npx playwright test; \
	status=$$?; \
	$(COMPOSE) up -d --wait backend; \
	exit $$status

test-all:
	$(COMPOSE) exec -T backend uv run pytest -v -m "not live_llm and not requires_openmetadata"
	$(COMPOSE) exec -T frontend sh -c "npx tsc --noEmit && npm test"

test-live:
	$(COMPOSE) exec -T -e RUN_LIVE_LLM=1 backend uv run pytest -v -m "live_llm"

coverage:
	$(COMPOSE) exec -T backend uv run pytest -q -m "not integration and not live_llm" --cov=app --cov-report=term-missing
	$(COMPOSE) exec -T frontend npx vitest run --coverage

demo:
	$(COMPOSE) up -d --build --wait
	$(COMPOSE) exec -T backend uv run alembic upgrade head
	$(COMPOSE) exec -T backend uv run python /infrastructure/scripts/seed_demo.py
	$(COMPOSE) exec -T backend uv run python /infrastructure/scripts/register_demo.py
	$(COMPOSE) exec -T backend uv run python /infrastructure/scripts/seed_semantics.py
	$(COMPOSE) exec -T backend uv run python /infrastructure/scripts/seed_docs.py
	@set -a && source .env && set +a && echo "ContextIQ Demo Ready:" && \
		echo "  Web UI:      http://localhost:$${FRONTEND_PORT:-3000}/login" && \
		echo "  API Docs:    http://localhost:$${BACKEND_PORT:-8000}/docs" && \
		echo "  Metrics:     http://localhost:$${BACKEND_PORT:-8000}/metrics" && \
		echo "  Dev Logins:  admin / analyst / viewer (passwords in .env: DEV_*_PASSWORD)"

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

gen-api:
	$(COMPOSE) exec -T backend uv run python -c "import json; from app.core.config import Settings; from app.main import create_app; print(json.dumps(create_app(Settings(_env_file=None, APP_ENV='test')).openapi()))" > frontend/openapi.json
	$(COMPOSE) exec -T frontend npm run gen:api
