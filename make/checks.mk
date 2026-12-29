# The one list of checks. `make verify` (through python-verify), the pull-request `checks` job in ci.yml, the push
# check in verify-changed.sh and pre-commit (`make checks STAGED=1`) all run `make checks`, so a check added here runs
# in every one of them and none can run a shorter list. A check is a name in CHECKS, the command that runs it and, for
# pre-commit, the staged paths that can change its result. Each is proven red by its own test or `--self-test`.
.PHONY: checks checks-list checks-history checks-push ci-local gha-verify requeue

##@ Checks

# The interpreter and tools each check runs on. verify-staged.sh points them at the checkout's own environment, since a
# `uv run` inside the export of a commit would install every member again.
PY ?= uv run python

# Who judges a baseline rise (scripts/baseline_history.py). Every run except `make checks-history` only defers: it prints
# the rise as not checked and passes, because the review is read from GitHub there. A run that sets the variable itself
# (CI's maintainer-review job) keeps its value. Unset outside make, the history checks fail.
REVIEW_GIVEN := $(OPS_STANDARDS_REVIEW)
export OPS_STANDARDS_REVIEW ?= deferred
PYTEST ?= $(PY) -m pytest -q -p no:cacheprovider
LINT_IMPORTS ?= uv run lint-imports --no-logo
PYRIGHT ?= uv run pyright
PNPM ?= pnpm
# Builds the TypeScript SDK when its sources are newer than its dist; the use-case runner type-checks against it.
SDK_TS_BUILD ?= bash scripts/ensure-sdk-ts-built.sh

CHECKS = \
  access-exceptions access-exceptions-commits access-exceptions-self-test \
  portable-store portable-store-commits \
  config-literals config-literals-commits \
  typed-boundaries typed-boundaries-commits \
  console-baselines console-baselines-commits \
  tests-typecheck-self-test tests-typecheck-commits \
  isolation-markings isolation-sites team-reads source-scans source-scans-listed \
  store-inventory roles-matrix sbom k8s-base caddyfile \
  ratchet-history lint-imports sdk-drift api-changelog api-changes-gap changelog-entries console-standards known-traps \
  downgrades owner-fills migration-heads migration-parents token-lifetime cross-service standards service-standards service-standards-self-test list-routes gateway-routes \
  release-doctor ci-trivial-self-test ci-ok-self-test ci-steps ci-steps-self-test ci-local-self-test new-migration-self-test builder-watch-self-test usecase-outputs usecase-lint usecase-lint-self-test usecase-drafts-commits usecase-deployed \
  staging-hold-tests staging-order-tests staging-batch-tests quarantine quarantine-self-test ci-usecases-self-test usecase-stories merge-dropped-checks pr-flow-self-test pr-flow-tests lane-self-test md-images md-images-self-test usecase-runner risk-lab \
  network-retries gateway-route ci-cache-settings docs-impact guide-page

# Access decided outside can(), the exceptions each lane may still hold, and the trailer a new line needs.
CHECK_ACCESS_PATHS = ^(services|packages)/[^/]+/src/.*\.py$$|^apps/(console|embed)/src/|^access-exceptions-allowlist\.txt$$|^docs/architecture/roles-and-permissions\.md$$|^scripts/(check_access_exceptions\.py|access-baselines/)
check-run.access-exceptions = $(PY) scripts/check_access_exceptions.py
check-paths.access-exceptions = $(CHECK_ACCESS_PATHS)
check-run.access-exceptions-commits = $(PY) scripts/check_access_exceptions.py --commits
check-paths.access-exceptions-commits = $(CHECK_ACCESS_PATHS)
check-run.access-exceptions-self-test = $(PY) scripts/check_access_exceptions.py --self-test
check-paths.access-exceptions-self-test = ^scripts/check_access_exceptions\.py$$

# Storage code that runs on PostgreSQL and not on SQL Server, beyond the member's portable-baseline.txt.
CHECK_PORTABLE_PATHS = ^(services|packages)/[^/]+/(src|migrations)/.*\.py$$|portable-baseline\.txt$$|^scripts/check_portable_store\.py$$
check-run.portable-store = $(PY) scripts/check_portable_store.py --strict
check-paths.portable-store = $(CHECK_PORTABLE_PATHS)
# The history checks read commits already made, so a staged commit can only change them by touching a baseline file.
check-run.portable-store-commits = $(PY) scripts/check_portable_store.py --commits
check-paths.portable-store-commits = (^|/)(portable|list-slice)-baseline\.txt$$

# A loopback fallback anywhere; a literal timeout or HTTP client beyond the member's config-literals-baseline.txt.
CHECK_CONFIG_PATHS = ^(services|packages)/[^/]+/(src/.*\.py|config-literals-baseline\.txt)$$|^scripts/check_config_literals\.py$$
check-run.config-literals = $(PY) scripts/check_config_literals.py --strict
check-paths.config-literals = $(CHECK_CONFIG_PATHS)
check-run.config-literals-commits = $(PY) scripts/check_config_literals.py --commits
check-paths.config-literals-commits = (^|/)config-literals-baseline\.txt$$

# A dict, gather, bare task, loose body or untyped reply beyond the member's typed-boundaries-baseline.txt; any print.
check-run.typed-boundaries = $(PY) scripts/check_typed_boundaries.py --strict
check-paths.typed-boundaries = ^(services|packages)/[^/]+/(src/.*\.py|typed-boundaries-baseline\.txt)$$|^scripts/check_typed_boundaries\.py$$
# The console's JSON baselines (data, palette, reuse): the history check the .txt ones have, and a self-test that plants a rise.
check-run.console-baselines = $(PY) scripts/check_console_baselines.py --self-test
check-paths.console-baselines = ^scripts/(check_console_baselines|baseline_history)\.py$$
check-run.console-baselines-commits = $(PY) scripts/check_console_baselines.py --commits
check-paths.console-baselines-commits = ^apps/console/scripts/[\w-]*baseline[\w-]*\.json$$
check-run.typed-boundaries-commits = $(PY) scripts/check_typed_boundaries.py --commits
check-paths.typed-boundaries-commits = (^|/)typed-boundaries-baseline\.txt$$
# Type errors in test files beyond the member's tests-typecheck-baseline.txt (the typecheck targets below run it).
check-run.tests-typecheck-self-test = $(PY) scripts/check_tests_typecheck.py --self-test
check-paths.tests-typecheck-self-test = ^scripts/(check_tests_typecheck|baseline_history)\.py$$
check-run.tests-typecheck-commits = $(PY) scripts/check_tests_typecheck.py --commits
check-paths.tests-typecheck-commits = (^|/)tests-typecheck-baseline\.txt$$

# Every table marked and indexed; the raw transaction, savepoint, relay and loop-health sites each service still holds.
check-run.isolation-markings = $(PYTEST) deploy/database/tests/test_isolation_markings.py deploy/database/tests/test_indexes.py
check-paths.isolation-markings = ^deploy/database/|^(services|packages)/[^/]+/(src|migrations)/
check-run.isolation-sites = $(PYTEST) packages/ops_store/tests/test_isolation_sites.py packages/ops_store/tests/test_relay_sites.py packages/ops_store/tests/test_loop_health.py
check-paths.isolation-sites = ^packages/ops_store/|^(services|packages)/[^/]+/(src|tests)/.*\.py$$

# A read of a team-owned table that names no team, and a team table with no marker. It reads source only, so it takes
# seconds; its test reads every service's and package's source, store folder or not.
check-run.team-reads = $(PYTEST) packages/ops_store/tests/test_team_reads.py
check-paths.team-reads = ^(services|packages)/[^/]+/src/.*\.py$$|^packages/ops_store/tests/test_team_reads\.py$$

# Tests that read the source of members they do not belong to. A member's own suite is planned only for its own change,
# so they run here, for a change to any file they read. They need no fixture, so no conftest.py is loaded (two cannot
# load in one run, and a service's refuses a run with no test database). Not here, a known gap: agents test_agent_governance
# (needs its service's fixtures), test_widget_kinds, test_no_private_chat_routes, and tests reading others' seeds, deploy
# files or openapi.json.
SOURCE_SCANS = \
  packages/ops_store/tests/test_background_keys.py packages/ops_store/tests/test_background_registry.py \
  packages/ops_store/tests/test_service_engines.py packages/ops_engine/tests/test_run_entry.py \
  deploy/database/tests/test_credentials_through_the_port.py \
  services/agents-service/tests/unit/test_no_model_names_in_code.py \
  services/platform-service/tests/test_risk_unrated_words.py \
  services/tools-service/tests/test_connection_reasons_in_console.py \
  services/platform-service/tests/test_tenancy_mode.py::test_only_tenant_creation_reads_the_mode
check-run.source-scans = $(PYTEST) --noconftest --import-mode=importlib $(SOURCE_SCANS)
check-paths.source-scans = ^(services|packages)/[^/]+/src/|^(builtin-plugins|plugins|scripts|examples)/|^apps/console/src/|^sdk/python/src/|^sdk/typescript/src/generated/platform\.ts$$|^services/platform-service/openapi\.json$$|^docs/architecture/migration/api-changes\.md$$|^\.importlinter$$|^(packages/(ops_store|ops_engine)|deploy/database|services/(agents|platform|tools)-service)/tests/(unit/)?test_(connection_reasons_in_console|background_keys|background_registry|service_engines|run_entry|credentials_through_the_port|no_model_names_in_code|risk_unrated_words|tenancy_mode)\.py$$

# A new test that reads other members' source is on no check until it is listed, and the script tests do not run on the
# pull request that adds one, so their guard runs here.
check-run.source-scans-listed = $(PYTEST) --noconftest scripts/tests/test_checks_list.py::test_a_test_that_reads_other_members_source_runs_when_that_source_changes
check-paths.source-scans-listed = ^(packages|services)/[^/]+/tests/|^deploy/(.+/)?test_[^/]+\.py$$|^make/checks\.mk$$|^scripts/tests/test_checks_list\.py$$

# The waiting lists of the pytest ratchets only fall, by their history (scripts/baseline_history.py).
check-run.ratchet-history = $(PYTEST) packages/ops_store/tests deploy/database/tests -k falls_in_the_history
check-paths.ratchet-history = ^packages/ops_store/tests/(isolation_sites|relay_sites|loop_health)/|^deploy/database/tests/test_indexes\.py$$

# Files written from code match it.
check-run.store-inventory = $(PY) scripts/store_inventory.py $(if $(CHECKS_WRITE),,--check)
check-paths.store-inventory = ^(services|packages)/[^/]+/(src|migrations)/|^docs/architecture/data\.md$$|^scripts/store_inventory\.py$$
check-run.roles-matrix = $(PY) scripts/roles_matrix.py $(if $(CHECKS_WRITE),,--check)
check-paths.roles-matrix = ^(services|packages)/[^/]+/(src|seed)/|^docs/architecture/roles-and-permissions\.md$$|^scripts/roles_matrix\.py$$
check-run.sbom = $(PY) scripts/sbom.py --check
check-paths.sbom = (^|/)pyproject\.toml$$|^uv\.lock$$|^docs/architecture/dependencies\.md$$
check-run.k8s-base = $(PY) deploy/k8s/generate.py --check
check-paths.k8s-base = ^deploy/compose/app\.yaml$$|^deploy/k8s/|^(services|packages)/[^/]+/src/[^/]+/settings\.py$$
check-run.sdk-drift = $(PY) sdk/generate.py --check
check-paths.sdk-drift = ^sdk/|^services/[^/]+/openapi\.json$$
# The use-case runner's type check and tests, the TypeScript half of the Deployed parity table among them; the console
# job's pnpm verify does not reach this package.
check-run.usecase-runner = $(SDK_TS_BUILD) && $(PNPM) --filter @ops-ai/usecase-runner verify
check-paths.usecase-runner = ^packages/usecase-runner/|^docs/usecases/lib/
# The SDK's next-major changelog lists every breaking row of the API changes page, and the page names every changed route.
check-run.api-changelog = $(PY) sdk/changelog_from_api_changes.py $(if $(CHECKS_WRITE),,--check)
check-paths.api-changelog = ^docs/architecture/migration/api-changes\.md$$|^docs/sdk/changelog-next-major\.md$$|^sdk/changelog_from_api_changes\.py$$
check-run.api-changes-gap = $(PY) sdk/api_changes_gap.py
check-paths.api-changes-gap = ^services/[^/]+/openapi\.json$$|^docs/architecture/migration/api-changes\.md$$|^sdk/api_changes_gap\.py$$

# A markdown image that does not load from the docs site: a relative path, raw.githubusercontent.com, or a site URL
# with no file under docs/ (apps/docs/scripts/copy-images.mjs publishes them).
check-run.md-images = $(PY) scripts/check_md_images.py
check-paths.md-images = \.md$$|^docs/.*\.(png|jpe?g|gif|svg|webp)$$|^scripts/check_md_images\.py$$|^apps/docs/src/lib/repo\.mjs$$
check-run.md-images-self-test = $(PY) scripts/check_md_images.py --self-test
check-paths.md-images-self-test = ^scripts/check_md_images\.py$$

# Layer directions and database drivers only in stores (.importlinter).
check-run.lint-imports = $(LINT_IMPORTS)
check-paths.lint-imports = ^(services|packages)/.*\.py$$|^\.importlinter$$|(^|/)pyproject\.toml$$

# What's new entries and the console's own standards, with the plants that prove the second can fail.
check-run.changelog-entries = node scripts/changelog-check.mjs --entries
check-paths.changelog-entries = ^changelog/|^roadmap\.json$$|^scripts/changelog-check\.mjs$$
check-run.console-standards = node apps/console/scripts/check-standards.mjs && node apps/console/scripts/check-standards.mjs --self-test
check-paths.console-standards = ^apps/console/

# Each folder guide's "Known traps" section: at most 12 lines, each `trigger => fix`, with the plants that prove it can fail.
check-run.known-traps = node scripts/check-known-traps.mjs && node scripts/check-known-traps.mjs --self-test
check-paths.known-traps = (^|/)CLAUDE\.md$$|^scripts/check-known-traps\.mjs$$

# The staging Caddyfile, validated by the Caddy the image runs (stg_deploy.sh runs the same check before building).
check-run.caddyfile = bash deploy/fly/check_caddyfile.sh && bash deploy/fly/check_caddyfile.sh --self-test
check-paths.caddyfile = ^deploy/fly/(Caddyfile|risk-lab\.caddy|model-gateway\.caddy|env\.sh|Dockerfile|check_caddyfile\.sh)$$

# The model gateway's proxy route, run through a real Caddy (the test fails, never skips, when Caddy is missing; CI
# installs the Dockerfile's pin in the jobs that run this list).
check-run.gateway-route = $(PYTEST) deploy/fly/tests/test_model_gateway_route.py
check-paths.gateway-route = ^deploy/fly/(Caddyfile|model-gateway\.caddy|env\.sh|Dockerfile|tests/test_model_gateway_route\.py)$$

# The risk lab's password gate, input checks and job limits (experiments/risk-team/lab). The proposal sample prints
# through Chromium, so that one case is left out where CHROMIUM_PATH is unset (CI); the others need no browser.
RISK_LAB_TESTS = experiments/risk-team/lab/tests/test_lab.py
check-run.risk-lab = $(PYTEST) $(RISK_LAB_TESTS) $(if $(CHROMIUM_PATH),,--deselect "$(RISK_LAB_TESTS)::test_each_shipped_sample_generates_files[proposal]")
check-paths.risk-lab = ^experiments/(risk-team|documents-split-view)/

# A migration whose downgrade() does nothing, beyond scripts/downgrades-waiting.txt, which only shrinks.
check-run.downgrades = $(PY) scripts/check_downgrades.py --all
check-paths.downgrades = /migrations/versions/.*\.py$$|^scripts/(check_downgrades\.py|downgrades-waiting\.txt)$$
# A migration that switches row_security off for a fill, which PostgreSQL refuses for a migrator that owns a FORCEd
# table but is no superuser; beyond scripts/row-security-off-waiting.txt (revisions before the upgrade floor), which only shrinks.
check-run.owner-fills = $(PY) scripts/check_owner_fills.py
check-paths.owner-fills = /migrations/versions/.*\.py$$|^scripts/(check_owner_fills\.py|row-security-off-waiting\.txt)$$
# A migration chain with two heads (two revisions after the same one), which Alembic refuses at the deploy.
check-run.migration-heads = $(PY) scripts/check_migration_heads.py
check-paths.migration-heads = /migrations/versions/.*\.py$$|^scripts/check_migration_heads\.py$$
# A migration already on the base that follows another revision: a database migrated before the change has it recorded
# and skips every revision now placed before it. Compared with the change's own base ($BASE_SHA in CI, else origin/develop).
check-run.migration-parents = $(PY) scripts/check_migration_parents.py
check-paths.migration-parents = /migrations/versions/.*\.py$$|^scripts/(check_migration_parents|check_migration_heads|ci-own-base)\.(py|sh)$$
# A merge commit that lost a named use case check one of its parents had. It warns and never fails.
check-run.merge-dropped-checks = $(PY) scripts/check_merge_dropped_checks.py
check-paths.merge-dropped-checks = ^docs/usecases/.*\.(py|mjs|js|ts)$$|^scripts/(check_merge_dropped_checks\.py|check_migration_parents\.py|ci-own-base\.sh)$$
# A use-case script that writes outside the one output root (evidenceDir / evidence_dir, or a temp dir).
check-run.usecase-outputs = $(PY) scripts/check_usecase_outputs.py
check-paths.usecase-outputs = ^docs/usecases/.*\.(mjs|js|ts|py|sh)$$|^scripts/check_usecase_outputs\.py$$
# Use cases: layout, doc-grade tabs, a check that can fail, red evidence (only where the private ledger is given); beyond
# scripts/usecase-lint-baseline.txt, which only shrinks. The self-test plants one fault per rule.
check-run.usecase-lint = $(PY) scripts/check_usecases.py
check-paths.usecase-lint = ^docs/usecases/|^apps/(console|embed)/src/|^packages/[^/]+/src/|^scripts/(check_usecases\.py|usecase_test_ids\.py|usecase-lint-baseline\.txt)$$
check-run.usecase-drafts-commits = $(PY) scripts/check_usecases.py --commits
check-paths.usecase-drafts-commits = ^scripts/usecase-lint-baseline\.txt$$
check-run.usecase-lint-self-test = $(PY) scripts/check_usecases.py --self-test
check-paths.usecase-lint-self-test = ^scripts/(check_usecases|usecase_test_ids)\.py$$
# A row the Deployed column marks safe whose script would call local addresses, skip its cleanup or touch shared state.
check-run.usecase-deployed = $(PY) scripts/check_usecases.py --deployed
check-paths.usecase-deployed = ^docs/usecases/|^scripts/check_usecases\.py$$|^docs/usecases/lib/deployed_guard\.py$$
# A test that mints a short-lived person token flakes under load; a service that imports another service, or that
# describes a shape services send each other differently from its ops_contracts class.
check-run.token-lifetime = $(PYTEST) scripts/tests/test_test_token_lifetime.py
check-paths.token-lifetime = (^|/)tests/.*\.py$$
check-run.cross-service = $(PYTEST) scripts/tests/test_no_cross_service_imports.py
check-paths.cross-service = ^services/[^/]+/(src|tests)/|^services/[^/]+/openapi\.json$$|^packages/contracts/src/|^scripts/tests/test_no_cross_service_imports\.py$$
# The code rules (environment read in one module, every route authenticated, no print or own logger): agents-service
# with its layer rules, every other service from scripts/check_service_standards.py (its WAITING list only shrinks).
check-run.standards = $(PY) services/agents-service/scripts/check_standards.py
check-paths.standards = ^(services|packages)/.*\.py$$
check-run.service-standards = $(PY) scripts/check_service_standards.py
check-paths.service-standards = ^(services|packages)/.*\.py$$|^scripts/check_service_standards\.py$$
check-run.service-standards-self-test = $(PY) scripts/check_service_standards.py --self-test
check-paths.service-standards-self-test = ^scripts/check_service_standards\.py$$
# Every list route pages and searches on the server (ListQuery or an /options page), or is on list-routes-allowlist.txt
# with its reason; the allowlist only shrinks. Read from the committed openapi.json files.
check-run.list-routes = $(PY) scripts/check_list_routes.py && $(PY) scripts/check_list_routes.py --self-test
check-paths.list-routes = ^services/[^/]+/openapi\.json$$|^list-routes-allowlist\.txt$$|^scripts/check_list_routes\.py$$

# Every /api/<service>/ path the console's clients call has a route in each gateway config (deploy/**/Caddyfile); a
# call the gateway leaves out falls through to the console and answers 404.
check-run.gateway-routes = $(PY) scripts/check_gateway_routes.py && $(PY) scripts/check_gateway_routes.py --self-test
check-paths.gateway-routes = ^deploy/.*Caddyfile$$|^deploy/compose/app\.yaml$$|^apps/console/src/lib/api/.*-http\.ts$$|^apps/console/src/lib/api/index\.ts$$|^scripts/check_gateway_routes\.py$$|^deploy/fly/Dockerfile$$|^packages/usecase-runner/src/console-build\.ts$$

# Strict types on the code and its tests: `packages` as one run, and each service through its own typecheck target. A new
# test file's untyped helper reached CI because nothing on this list type-checked tests. Pre-commit runs only the members
# whose files are staged. Code outside tests stays at zero errors; a test file may hold no more than its row in the
# member's tests-typecheck-baseline.txt (scripts/check_tests_typecheck.py), which only falls.
TYPED_SERVICES = agents-service documents-service files-service kb-service models-service mono platform-service runner-service tools-service
CHECK_TYPED = typecheck-packages $(addprefix typecheck-,$(TYPED_SERVICES))
CHECKS += $(CHECK_TYPED)
check-run.typecheck-packages = $(PY) scripts/check_tests_typecheck.py packages
check-paths.typecheck-packages = ^packages/.*(\.pyi?|/tests-typecheck-baseline\.txt)$$|^pyproject\.toml$$|^scripts/check_tests_typecheck\.py$$
$(foreach s,$(TYPED_SERVICES),$(eval check-run.typecheck-$(s) = $$(MAKE) -C services/$(s) typecheck))
$(foreach s,$(TYPED_SERVICES),$(eval check-paths.typecheck-$(s) = ^services/$(s)/.*\.pyi?$$$$|^services/$(s)/tests-typecheck-baseline\.txt$$$$|^scripts/check_tests_typecheck\.py$$$$|^services/$(s)/pyproject\.toml$$$$|^pyproject\.toml$$$$))

# The same function or component in a second place, under any name (LY7), beyond scripts/second-copies-baseline.txt,
# which only shrinks. `second-copies` reads files alone, so a shallow checkout is enough for it; TypeScript's parser comes
# with `pnpm install`. `second-copies-commits` reads the commits that added a row, so it needs the history since the list began.
CHECKS += second-copies second-copies-commits
check-run.second-copies = $(PY) scripts/check_second_copies.py
check-paths.second-copies = ^(services|packages|apps|sdk|builtin-plugins|scripts|deploy)/.*\.(py|tsx?|jsx?|mjs)$$|^scripts/second-copies-baseline\.txt$$
check-run.second-copies-commits = $(PY) scripts/check_second_copies.py --commits
check-paths.second-copies-commits = ^scripts/second-copies-baseline\.txt$$

# STAGED=1 runs a check only when a staged path can change its result. STAGED_FILES names a file of staged paths, one
# a line (verify-staged.sh passes its own, read from the commit's index); unset, the index is read.
checks-staged = $(if $(STAGED_FILES),cat $(STAGED_FILES),git diff --cached --name-only --diff-filter=ACMRD)
CHECKS_FAILED = $(eval CHECKS_FAILED := $(shell mktemp -t ops-checks.XXXXXX))$(CHECKS_FAILED)
# The whole command goes to keep_going.sh as one argument: unquoted, the shell splits `A && B` at the && and a failing B
# is never recorded.
keep-check = $(ROOT)/scripts/keep_going.sh $(CHECKS_FAILED) bash -c '$(check-run.$(1))'
check-step = $(if $(STAGED),if $(checks-staged) | grep -qE '$(check-paths.$(1))'; then )echo "== $(1)"; $(call keep-check,$(1))$(if $(STAGED),; fi);

# CHECKS_PART=i/n runs one part of the list, divided by the seconds in scripts/test_seconds.json: CI runs two parts in
# two jobs. Unset, the whole list. A part that names nothing is an error, never a run of nothing.
CHECKS_RUN = $(if $(CHECKS_PART),$(or $(shell python3 $(ROOT)/scripts/test_shard.py --checks '$(CHECKS_PART)' $(CHECKS)),$(error CHECKS_PART=$(CHECKS_PART) is not a part of the check list)),$(CHECKS))

checks: ## Every check on the one list (CHECKS), each run to the end and the failures listed; STAGED=1 runs those the staged paths can change; CHECKS_PART=i/n one part; make checks-list prints them
	@rm -f $(CHECKS_FAILED)
	@$(foreach c,$(CHECKS_RUN),$(call check-step,$(c)))
	@$(ROOT)/scripts/keep_going.sh --report $(CHECKS_FAILED)

# The checks that read history, as CI's maintainer-review job runs them after scripts/check_review_approval.py has set
# OPS_STANDARDS_REVIEW: `required` fails a rise in a baseline, `approved` passes it, `deferred` prints it as not checked.
CHECKS_HISTORY = access-exceptions-commits portable-store-commits config-literals-commits typed-boundaries-commits console-baselines-commits \
  tests-typecheck-commits ratchet-history usecase-drafts-commits
CHECKS_HISTORY += second-copies-commits
# The review is the one given, else the one GitHub holds for this branch's pull request (`required` when it cannot be
# read), so a rise fails here unless a maintainer approved it. `make verify` runs this too.
checks-history: export OPS_STANDARDS_REVIEW = $(or $(REVIEW_GIVEN),$(shell $(PY) scripts/check_review_approval.py --local))
checks-history: ## The history checks alone, for the pull request's review job (OPS_STANDARDS_REVIEW=required|approved)
	@rm -f $(CHECKS_FAILED)
	@$(foreach c,$(CHECKS_HISTORY),echo "== $(c)"; $(call keep-check,$(c));)
	@$(ROOT)/scripts/keep_going.sh --report $(CHECKS_FAILED)

# Every `run:` step in ci.yml has a local twin or a stated reason it has none (scripts/ci_steps.json).
check-run.ci-steps = $(PY) scripts/ci_steps.py --check
check-paths.ci-steps = ^\.github/workflows/ci\.yml$$|^\.github/actions/|^scripts/ci_steps\.(py|json)$$
check-run.ci-steps-self-test = $(PY) scripts/ci_steps.py --self-test
check-paths.ci-steps-self-test = ^scripts/ci_steps\.py$$

# A workflow or action step that runs apt, a pull or a clone outside scripts/retry-network.sh, the one retry owner (an
# outage of apt or Docker Hub ended the job on the first answer); its test plants each offence and the clean forms.
# A feat or fix commit that edits a reader page (its docs go in their own commit, through the docs review), and a policy key or
# title this change retired or renamed that a reader page still names. Compared with the change's own base ($BASE_SHA in CI).
check-run.docs-impact = $(PY) scripts/check_docs_impact.py
check-paths.docs-impact = ^packages/ops_access/src/ops_access/policies\.py$$|^scripts/check_docs_impact\.py$$
# A command of `opsai` that sends a request itself instead of calling the client (UI7), beyond
# sdk/python/cli-calls-baseline.txt, which only shrinks. The first reads files only, so any copy will do; the second reads the list's history.
CHECKS += cli-calls cli-calls-commits
CHECKS_HISTORY += cli-calls-commits
check-run.cli-calls = $(PY) scripts/check_cli_calls.py
check-paths.cli-calls = ^sdk/python/src/ops_ai/(cli\.py$$|_cli/)|^sdk/python/cli-calls-baseline\.txt$$|^scripts/(check_cli_calls|check_config_literals|baseline_history)\.py$$
check-run.cli-calls-commits = $(PY) scripts/check_cli_calls.py --commits
check-paths.cli-calls-commits = ^sdk/python/cli-calls-baseline\.txt$$
# More new tests than the change's budget (TS2). It warns and never fails.
CHECKS += test-budget
check-run.test-budget = $(PY) scripts/check_test_budget.py
check-paths.test-budget = (^|/)(test_[^/]*|[^/]*_test)\.py$$|\.(test|spec|browser)\.[mc]?[jt]sx?$$|^scripts/((check_test_budget|check_test_ownership|check_migration_parents|push_gate)\.py|ci-own-base\.sh)$$
# The client guide page and the install guide are what docs/guide/ builds; `node scripts/docs/build_guide.mjs` writes them.
# Pre-commit compares them only when a built page or its builder is staged, since the page of a guide change is built and
# committed after the text; a tree without node packages leaves it to CI, which compares on every change.
check-run.guide-page = $(if $(STAGED),[ -d node_modules/marked ] || { echo "guide-page: no node packages in this tree; CI compares the page"; exit 0; }; )node scripts/docs/build_guide.mjs --check && node scripts/docs/build_guide.mjs --self-test
check-paths.guide-page = ^docs/deploy/(client-install-guide\.html|install-guide\.md)$$|^scripts/docs/build_guide\.mjs$$
check-run.network-retries = $(PY) scripts/check_network_retries.py
check-paths.network-retries = ^\.github/.*\.ya?ml$$|^scripts/(check_network_retries\.py|retry-network\.sh)$$

# A service that reads a setting by name which config/ci-cache-settings.json does not list: the result cache could not
# put its value in the job's hash, so that job would run with no stored result; or code that names a path the cache leaves
# out of every key (UNREAD), which a suite may then read without a change to it missing the cache (scripts/ci_cache.py).
check-run.ci-cache-settings = $(PY) scripts/ci_cache.py check
check-paths.ci-cache-settings = ^(services|packages|sdk)/.*(\.py|\.sh|\.mk|/Makefile)$$|^config/ci-cache-settings\.json$$|^scripts/(ci_cache|dependants)\.py$$

# The jobs CI would run for this change (scripts/ci-plan.sh + ci.yml), side by side, each on its own database and ports.
check-run.staging-hold-tests = $(PYTEST) scripts/tests/test_staging_hold.py
check-paths.staging-hold-tests = ^scripts/(staging_hold\.py|tests/test_staging_hold\.py)$$|^\.github/workflows/deploy-staging\.yml$$
check-run.staging-order-tests = $(PYTEST) scripts/tests/test_staging_order.py
check-paths.staging-order-tests = ^scripts/(staging_order\.py|tests/test_staging_order\.py)$$|^\.github/workflows/deploy-staging\.yml$$
check-run.staging-batch-tests = $(PYTEST) scripts/tests/test_staging_batch.py
check-paths.staging-batch-tests = ^scripts/(staging_batch\.py|tests/test_staging_batch\.py)$$
check-run.quarantine = $(PY) scripts/quarantine.py check --shape
check-paths.quarantine = ^config/quarantine\.json$$|^scripts/quarantine\.py$$
check-run.quarantine-self-test = $(PY) scripts/quarantine.py --self-test
check-paths.quarantine-self-test = ^scripts/quarantine\.py$$
check-run.ci-usecases-self-test = $(PY) scripts/ci_usecases.py --self-test
check-paths.ci-usecases-self-test = ^scripts/(ci_usecases|quarantine)\.py$$|^scripts/agents/(affected_usecases\.py|usecase_map\.json)$$
check-run.usecase-stories = $(PY) scripts/ci_usecases.py stories
check-paths.usecase-stories = ^packages/usecase-bdd/features/|^scripts/ci_usecases\.py$$
check-run.ci-local-self-test = $(PY) scripts/ci_local.py --self-test
check-paths.ci-local-self-test = ^scripts/ci_local\.py$$|^\.github/workflows/ci\.yml$$

check-run.new-migration-self-test = $(PY) scripts/new_migration.py --self-test
check-paths.new-migration-self-test = ^scripts/new_migration\.py$$
# The release is one flow (docs/deploy/release.md): no stale mention of the old ones, matching versions, the page lists
# the targets that exist. `make release-doctor LIVE=1` adds the checks that read GitHub.
check-run.release-doctor = $(PY) scripts/release_doctor.py
check-paths.release-doctor = ^(docs/deploy/release\.md|make/release\.mk|scripts/release.*|deploy/release/version|sdk/typescript/package\.json|sdk/python/pyproject\.toml|sdk/python/src/ops_ai/__init__\.py|uv\.lock|\.github/workflows/.*)$$
check-run.ci-trivial-self-test = $(PY) scripts/ci_trivial.py --self-test
check-paths.ci-trivial-self-test = ^scripts/ci_trivial\.py$$
check-run.ci-ok-self-test = $(PY) scripts/ci_ok.py --self-test
check-paths.ci-ok-self-test = ^scripts/(ci_ok|ci_usecases|quarantine)\.py$$|^config/quarantine\.json$$
check-run.pr-flow-self-test = $(PY) scripts/pr_flow.py --self-test
check-paths.pr-flow-self-test = ^scripts/pr_flow\.py$$
# The review carry-over and the shared-CI-file warning on real git; make relabel shares the carry-over decision. Also that
# every file .github/CODEOWNERS gives to the gate owners is a strong path in config/review-levels.txt.
check-run.pr-flow-tests = $(PYTEST) scripts/tests/test_pr_flow.py scripts/tests/test_pr_status.py scripts/tests/test_docs_review_gate.py
check-paths.pr-flow-tests = ^scripts/(pr_flow|pr_status)\.py$$|^scripts/tests/test_(pr_(flow|status)|docs_review_gate)\.py$$|^config/(review-levels|docs-public-paths)\.txt$$|^\.github/CODEOWNERS$$
check-run.lane-self-test = bash scripts/lane.sh --self-test
check-paths.lane-self-test = ^scripts/lane\.sh$$
check-run.builder-watch-self-test = bash scripts/builder-watch.sh --self-test
check-paths.builder-watch-self-test = ^scripts/builder-watch\.sh$$

# The runner is written out, not a variable: a CI_LOCAL in the environment or on the command line would stand in for
# it and log a pass without a run. The commit is read once, before the run, and ci-log refuses when HEAD has moved.
ci-local: db-up ## CI's planned jobs run here in parallel (BASE=origin/develop, JOBS=<cores/2>, JOB=a,b job names or labels, FULL=1, PLAN=1; OUT=<file>.json result; RERUN=<file>.json only its red jobs; SHARDS=n SHARD=i; UCS="uc-1:api uc-2" adds use cases); exit 1 on any failure
	@sha=$$(git -C $(ROOT) rev-parse HEAD); uv run python $(ROOT)/scripts/ci_local.py --base "$${BASE:-origin/develop}" $(if $(JOBS),--jobs $(JOBS)) $(if $(JOB),--job "$(JOB)") $(if $(FULL),--full) $(if $(PLAN),--plan) $(if $(OUT),--out "$(OUT)") $(if $(RERUN),--rerun "$(RERUN)") $(if $(SHARDS),--shards $(SHARDS) --shard $(or $(SHARD),1)) $(if $(UCS),--uc $(UCS)); rc=$$?; \
	  $(if $(PLAN),:,python3 $(ROOT)/scripts/walk_log.py ci-log --tree $(ROOT) --sha "$$sha" --rc $$rc --base "$${BASE:-origin/develop}" $(if $(or $(JOB),$(RERUN),$(SHARDS)),--partial)); exit $$rc

checks-push: ## Before a push: the checks that turn most pull requests red, on what the branch changed (BASE= JOBS=3); a regenerated page stops it until committed
	@python3 $(ROOT)/scripts/checks_push.py

checks-list: ## Print each check on the list with the command it runs
	@$(foreach c,$(CHECKS),printf '%s\t%s\n' '$(c)' '$(check-run.$(c))';)

ci-full-run: ## Start develop's full run when one is owed and nothing has merged to start it (the newest commit has none, the last is over 3 hours old or red); safe to repeat
	@python3 $(ROOT)/scripts/ci_clock.py start

gha-verify: ## The full `make verify` and the SQL Server tests on GitHub for BRANCH (verify-full.yml): start it, watch it, print the first error line of each failed job; exit 1 when red
	@test -n "$(BRANCH)" || { echo "usage: make gha-verify BRANCH=<branch>"; exit 2; }
	@python3 $(ROOT)/scripts/pr_flow.py verify --branch "$(BRANCH)"

requeue: ## Pull request PR=N: out of the merge queue, then back in at the end once its checks pass (after a fix pushed to a queued branch)
	@test -n "$$PR" || { echo "usage: make requeue PR=<number>"; exit 2; }
	@env -u BASH_ENV -u ENV bash $(ROOT)/scripts/requeue.sh "$$PR"

test-seconds: ## Refresh scripts/test_seconds.json (the shards' weights) from the newest develop runs' green jobs; needs gh
	@uv run --quiet --project $(ROOT) python $(ROOT)/scripts/test_seconds.py
