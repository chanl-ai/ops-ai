# mono: every Python service and the workflow worker in one process (make up MONO=1). No port, routes or database of
# its own.
PY_DIRS := src tests

.PHONY: help lint typecheck test verify clean

help: ## This list
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "} {printf "  %-10s %s\n", $$1, $$2}'

lint: ## ruff format check and lint
	uv run ruff format --check $(PY_DIRS)
	uv run ruff check $(PY_DIRS)

typecheck: ## Strict pyright
	uv run pyright $(PY_DIRS)

test: ## pytest; T= runs only those files
	uv run pytest $(T)

verify: lint typecheck test ## lint, typecheck and test

clean: ## Remove caches
	rm -rf .pytest_cache .ruff_cache
