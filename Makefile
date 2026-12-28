# Ops AI. The root Makefile only orchestrates: it includes make/*.mk by concern and delegates to each service's own
# Makefile with $(MAKE) -C. Strategy and the daily commands: docs/architecture/make.md. `make help` lists the targets.
.DEFAULT_GOAL := help
.PHONY: help agent-preflight install verify clean

include make/env.mk
include make/dev.mk
include make/cli.mk
include make/db.mk
include make/db-scripts.mk
include make/release.mk
include make/pr.mk
include make/gateway.mk
include make/update.mk
include make/staging.mk
include make/services.mk
include make/console.mk
include make/python.mk
include make/checks.mk
include make/setup.mk
include make/deps.mk
include make/docs.mk
include make/sdk.mk
include make/usecase.mk
include make/uc.mk
include make/experiments.mk
include make/git.mk
include make/preview.mk
include make/plugins.mk
include make/box.mk
include make/agents.mk
include make/videos.mk

##@ General

help: ## List targets
	@awk "$$HELP_AWK" $(MAKEFILE_LIST)
	@printf '\nPer service (generated; SERVICES=%s)\n' "$(SERVICES)"
	@printf '  %-20s %s\n' "<verb>-<svc>" "make -C <svc dir> <verb>; verbs: $(SERVICE_VERBS)"

print-env-check: ## make print-env-check [KEYS='A B']: whether each named key is set in make's environment (names only, never values)
	@for k in $(or $(KEYS),SF_TEST_USERNAME OPS_MODELS_KEY); do if [ -n "$$(printenv "$$k")" ]; then echo "$$k: set"; else echo "$$k: not set"; fi; done

agent-preflight: ## A builder's first step: make agent-preflight CARD=c-1 (needs CL_AGENT); one line and exit 1 if not ready
	@python3 scripts/agents/preflight.py "$(CARD)"

install: console-install python-install ## Install the console and the Python workspace, for contributors (only the opsai command: make install-cli)
	@bash scripts/install-oasdiff.sh || echo "install: oasdiff was not installed, so \`make checks\` cannot compare the API documents; run scripts/install-oasdiff.sh when GitHub is reachable"

verify: console-verify docs-verify python-verify sdk-verify changelog-verify ## Everything a commit must pass (scripted model only)

changelog-verify: ## What's new entries and Coming next items are written for a person using the console
	node scripts/changelog-check.mjs --entries
	node scripts/changelog-check.mjs --self-test >/dev/null

clean: ## Remove logs, pids and caches (stop the stack first)
	rm -rf .logs .run .ruff_cache .pytest_cache
	@$(foreach s,$(SERVICES),$(MAKE) -s -C $(SVC_DIR_$(s)) clean;)
