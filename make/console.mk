# The console. `dev` and `dev-runtime` run it in the foreground; `make up` runs it in the background with the rest.
.PHONY: console-install dev dev-runtime console-verify console-test

##@ Console

console-install: ## pnpm install (also installs the pre-commit hook)
	pnpm install

dev: ## Console on the mock API, http://localhost:3016 (foreground)
	pnpm dev

dev-runtime: ## Console with chat on the agents service (:8700), http://localhost:3017 (foreground)
	pnpm dev:runtime

console-verify: ## Type-check the console and run its standards check
	pnpm --filter @ops-ai/console verify

# node reads a test path as a pattern, so the brackets of a route folder ([id]) are escaped.
console-test: ## One console or embed unit test file: FILE=apps/console/src/lib/nav.test.ts
	@case "$$FILE" in */../*) false;; apps/console/*.test.ts|apps/embed/*.test.ts) [ -f "$$FILE" ];; *) false;; esac || { \
		echo "make console-test: FILE= names an existing *.test.ts under apps/console or apps/embed, not '$$FILE'"; exit 2; }
	@sh scripts/ensure-sdk-ts-built.sh
	@app=$$(printf '%s' "$$FILE" | cut -d/ -f1-2); cd "$$app" && node --test "$$(printf '%s' "$${FILE#$$app/}" | sed 's/[][]/[&]/g')"
