# The uv workspace: packages/ plus the services.
.PHONY: python-install python-verify python-lint python-pool python-checks python-scripts sbom test test-impacted agent-guard

##@ Python

# Every check runs even after one fails, and the run fails at the end listing each failed check: a check that
# stopped the run hid every red after it, and the rule-5 failure reached HEAD behind a lint error that way.
# VERIFY_FAILED is one temporary file per make run, made on first use, so builders verifying at once never share it.
VERIFY_FAILED = $(eval VERIFY_FAILED := $(shell mktemp -t ops-verify.XXXXXX))$(VERIFY_FAILED)
KEEP = $(ROOT)/scripts/keep_going.sh $(VERIFY_FAILED)

python-install: ## uv sync for packages/ and services/; from UV_DEFAULT_INDEX instead when it is set (behind a mirror)
ifdef UV_DEFAULT_INDEX
	bash $(ROOT)/scripts/install_via_mirror.sh
else
	uv sync --frozen
endif

# Tests never run on the stack's database: each make run makes its own throwaway one (OPS_TEST_DATABASE_URL, make/env.mk)
# on the stack's PostgreSQL, so no second stack is needed beside `make up`.
test: db-up ## Tests on a throwaway database: PKG=packages/<x>|services/<x> runs that member's (T= some files, PAR=<n> on n workers where proven, at most PAR_MAX); no PKG runs what changed since origin/develop
ifdef PKG
	@[ -d "$(PKG)" ] || { echo "make test: no folder $(PKG)"; exit 2; }
ifneq ($(wildcard $(PKG)/Makefile),)
	@$(MAKE) -s -C "$(PKG)" test $(if $(T),T="$(T)") $(if $(PAR),PAR=$(PAR)) $(if $(PAR_AUTO),PAR_AUTO=$(PAR_AUTO))
else
	@$(TEST_DB) uv run --directory "$(PKG)" pytest -q $(or $(T),tests)
endif
else
	@scripts/verify-changed.sh "$$(git merge-base origin/develop HEAD)"
endif

# What a builder runs while working: only the tests the change can affect, with the pick and the reason printed.
# PLAN=1 prints the pick and stops. CI and nightly keep the whole suites (`make verify`).
test-impacted: ## Run only the tests a change since BASE (default origin/develop) can affect, several files of a proven suite on workers; PLAN=1 prints the pick only
	@uv run python scripts/impacted_tests.py --base "$${BASE:-origin/develop}" $(if $(PLAN),--list)

# Registered like git-rules.py: one PreToolUse hook on Bash in the checkout's own Claude Code project settings (not tracked).
agent-guard: ## Check the agent wait guard and print the hook entry that registers it
	@python3 scripts/agent-guard.py --self-test
	@echo 'register: {"matcher":"Bash","hooks":[{"type":"command","command":"python3 \"$$CLAUDE_PROJECT_DIR\"/scripts/agent-guard.py"}]} under hooks.PreToolUse'

# The steps of python-verify as canned recipes, so the pieces can run alone: the repo job in ci.yml runs each of
# python-lint, python-pool (one pool entry per run), python-checks and python-scripts as its own job in parallel.
define PY_LINT
	$(KEEP) uv run ruff format --check packages
	$(KEEP) uv run ruff check packages
endef
define PY_POOL
	@mkdir -p $(VERIFY_LOGS)
	@# The suites side by side; each writes its own log, printed below in a fixed order once all have ended.
	-@$(MAKE) -s -k -j$(VERIFY_JOBS) $(VERIFY_POOL) VERIFY_FAILED=$(VERIFY_FAILED) VERIFY_LOGS=$(VERIFY_LOGS)
	@for job in $(VERIFY_POOL); do echo "== $$job"; cat $(VERIFY_LOGS)/$$job.log 2>/dev/null; done; rm -rf $(VERIFY_LOGS)
endef
# The one list of checks (make/checks.mk): the standards ratchets, the files written from code, import directions
# and the SDK drift check, which the pull-request checks job and pre-commit run too. The rises the pull request made
# need a maintainer's approval, read from GitHub; red until it exists.
define PY_CHECKS
	$(KEEP) $(MAKE) -s checks
	$(KEEP) $(MAKE) -s checks-history
endef
# Test files run whole on one worker (--dist loadfile), as PAR does for the services. SCRIPTS_PART=i/n runs one part
# of them (scripts/test_shard.py), as CI's two script test jobs do.
SCRIPTS_FILES = $(if $(SCRIPTS_PART),$(or $(addprefix scripts/,$(shell python3 $(ROOT)/scripts/test_shard.py $(ROOT)/scripts/tests '$(SCRIPTS_PART)')),$(error SCRIPTS_PART=$(SCRIPTS_PART) is not a part of the script tests)),scripts/tests)
define PY_SCRIPTS
	$(KEEP) uv run pytest -q -n auto --dist loadfile $(SCRIPTS_FILES)
endef

python-verify: ## Lint and type-check packages, then verify each service with model keys unset
	@rm -f $(VERIFY_FAILED)
	$(PY_LINT)
	$(PY_POOL)
	$(PY_CHECKS)
	$(PY_SCRIPTS)
	@$(ROOT)/scripts/keep_going.sh --report $(VERIFY_FAILED)

python-lint: ## python-verify's lint and format of packages alone
	@rm -f $(VERIFY_FAILED)
	$(PY_LINT)
	@$(ROOT)/scripts/keep_going.sh --report $(VERIFY_FAILED)

python-pool: ## python-verify's suites alone; VERIFY_POOL="pool-store ..." picks them (CI runs one per job)
	@rm -f $(VERIFY_FAILED)
	$(PY_POOL)
	@$(ROOT)/scripts/keep_going.sh --report $(VERIFY_FAILED)

python-checks: ## python-verify's check list and maintainer-review history alone
	@rm -f $(VERIFY_FAILED)
	$(PY_CHECKS)
	@$(ROOT)/scripts/keep_going.sh --report $(VERIFY_FAILED)

python-scripts: ## The script tests alone, on pytest-xdist workers
	@rm -f $(VERIFY_FAILED)
	$(PY_SCRIPTS)
	@$(ROOT)/scripts/keep_going.sh --report $(VERIFY_FAILED)

# The suites share nothing but the machine, so they run side by side: one after another they used one of 14
# cores and a full run took about 21 minutes. Each service verify and each database-backed package suite gets its own
# test database, <db>_<name>, so none waits on another's locks or reads its rows. agents-service, the longest suite,
# starts first so the run does not end waiting on it alone. VERIFY_JOBS sets the width: the Mac is shared by builders.
VERIFY_JOBS ?= 4
VERIFY_LOGS = $(eval VERIFY_LOGS := $(shell mktemp -d -t ops-verify-logs.XXXXXX))$(VERIFY_LOGS)
VERIFY_POOL := pool-agents pool-tools pool-platform pool-pyright pool-kb pool-models pool-files pool-documents \
  pool-runner pool-mono pool-store pool-engine pool-packages pool-deploy
.PHONY: $(VERIFY_POOL)
# One pool job: `$(call pool_job,<name>,<command>)` runs the command through keep_going into <name>.log.
pool_job = $(KEEP) bash -c '$(2)' > $(VERIFY_LOGS)/$(1).log 2>&1
db_for = $(OPS_TEST_DATABASE_URL)_$(1)

pool-agents:
	@$(call pool_job,$@,env -u OPENAI_API_KEY -u ANTHROPIC_API_KEY OPS_TEST_DATABASE_URL=$(call db_for,agents) $(MAKE) -k -C $(SVC_DIR_agents) verify)
pool-tools:
	@$(call pool_job,$@,OPS_TEST_DATABASE_URL=$(call db_for,tools) $(MAKE) -k -C $(SVC_DIR_tools) verify)
pool-platform:
	@$(call pool_job,$@,OPS_TEST_DATABASE_URL=$(call db_for,platform) $(MAKE) -k -C services/platform-service verify)
pool-kb:
	@$(call pool_job,$@,OPS_TEST_DATABASE_URL=$(call db_for,kb) $(MAKE) -k -C $(SVC_DIR_kb) verify)
pool-models:
	@$(call pool_job,$@,OPS_TEST_DATABASE_URL=$(call db_for,models) $(MAKE) -k -C services/models-service verify)
pool-files:
	@$(call pool_job,$@,OPS_TEST_DATABASE_URL=$(call db_for,files) $(MAKE) -k -C services/files-service verify)
pool-documents:
	@$(call pool_job,$@,OPS_TEST_DATABASE_URL=$(call db_for,documents) $(MAKE) -k -C services/documents-service verify)
pool-runner:
	@$(call pool_job,$@,OPS_TEST_DATABASE_URL=$(call db_for,runner) $(MAKE) -k -C services/runner-service verify)
pool-mono:
	@$(call pool_job,$@,OPS_TEST_DATABASE_URL=$(call db_for,mono) $(MAKE) -k -C services/mono verify)
pool-pyright:
	@$(call pool_job,$@,uv run python scripts/check_tests_typecheck.py packages)
# Both names: the hang watch's tests read OPS_TEST_DATABASE_URL, whose base database no pool job creates.
pool-store:
	@$(call pool_job,$@,uv run python scripts/test_db.py $(call db_for,store) && cd packages/ops_store && OPS_TEST_DATABASE_URL=$(call db_for,store) OPS_DATABASE_URL=$(call db_for,store) uv run pytest)
pool-engine:
	@$(call pool_job,$@,uv run python scripts/test_db.py $(call db_for,engine) && cd packages/ops_engine && OPS_TEST_DATABASE_URL=$(call db_for,engine) OPS_DATABASE_URL=$(call db_for,engine) uv run pytest)
pool-packages:
	@$(call pool_job,$@,set -e; for p in ops_ingest ops_policy ops_identity ops_access ops_email ops_signin ops_service_kit ops_sources ops_document_model ops_office; do (cd packages/$$p && uv run pytest); done; cd packages/ops_store && uv run pytest tests/test_schema_version.py)
pool-deploy:
	@$(call pool_job,$@,uv run pytest deploy/database/tests && uv run pytest -q deploy/k8s/tests && uv run pytest -q deploy/images/converter/tests)

sbom: ## Regenerate docs/architecture/dependencies.md from uv.lock (run after any lock change)
	uv run python scripts/sbom.py
