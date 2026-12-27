# kb-service: department knowledge bases, their file sources, and passages with page and section, on :8740
# (docs/services/kb-service/overview.md). Its tables have their own migration chain (alembic_version_kb).
SERVICE_NAME := kb-service
SERVICE_STATUS := first slice: knowledge bases, file sources, Postgres full-text retrieval
OWN_VERBS := install run test lint typecheck checks verify migrate clean openapi openapi-check

PY_DIRS := src tests migrations scripts

##@ Knowledge service

install: ## uv sync for the workspace
	uv sync --frozen

run: ## Serve on :8740
	$(call STACK_RUN,kb)

migrate: ## Apply this service's own migrations (version table alembic_version_kb)
	uv run alembic upgrade head

lint: ## ruff format check and lint
	uv run ruff format --check $(PY_DIRS)
	uv run ruff check $(PY_DIRS)

typecheck: ## Strict pyright, test-file errors held to tests-typecheck-baseline.txt
	uv run python $(ROOT)/scripts/check_tests_typecheck.py $(PY_DIRS)

test: ## pytest on the test database (make db-up); T= runs only those files
	$(TEST_DB) uv run pytest $(PYTEST_PAR) $(T)

verify: checks test ## lint, typecheck, the OpenAPI gate and test

checks: lint typecheck openapi-check ## Everything verify runs but the tests; CI runs it beside the test shards

openapi-check: ## openapi.json matches the app, every route named, tagged and typed (or on the shrinking allowlist)
	uv run python scripts/check_openapi.py

openapi: ## Regenerate openapi.json after a route change
	uv run python scripts/check_openapi.py --write

clean: ## Remove caches
	rm -rf .pytest_cache .ruff_cache

include ../../make/service-stub.mk
