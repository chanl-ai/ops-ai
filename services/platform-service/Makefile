# platform-service: the identity issuer on :8710, with API-key introspection on :8711 bound to localhost.
# Tenants, teams, members, sessions, API keys and audit; the only service that mints
# tokens (docs/services/platform-service/overview.md). Its tables have their own migration chain
# (alembic_version_platform).
STACK_SVC := platform
include ../../make/service-common.mk
.PHONY: install run test lint typecheck checks verify migrate clean openapi-check

PY_DIRS := src tests migrations scripts

##@ Platform service

install: ## uv sync for the workspace
	uv sync --frozen

run: ## Serve in the foreground on :8710 and :8711; in dev it seeds team_ops and signs with the dev key
	$(call STACK_RUN,platform)

migrate: ## Apply this service's own migrations (version table alembic_version_platform)
	uv run alembic upgrade head

lint: ## ruff format check and lint
	uv run ruff format --check $(PY_DIRS)
	uv run ruff check $(PY_DIRS)

typecheck: ## Strict pyright, test-file errors held to tests-typecheck-baseline.txt
	uv run python $(ROOT)/scripts/check_tests_typecheck.py $(PY_DIRS)

test: ## pytest on the test database (make db-up); T= runs only those files
	$(TEST_DB) uv run pytest $(PYTEST_PAR) $(T)

openapi-check: ## openapi.json matches the apps and every operation is typed
	uv run python scripts/check_openapi.py

verify: checks test ## lint, typecheck, the OpenAPI gate and test

checks: lint typecheck openapi-check ## Everything verify runs but the tests; CI runs it beside the test shards

clean: ## Remove caches
	rm -rf .pytest_cache .ruff_cache

