# Use-case tests: the central API, SDK, CLI and UI checks (docs/usecases/README.md). Each service keeps its own unit
# tests; these targets only call scripts/usecase.mjs, which runs one script per use case and layer. Scripts start the
# agents service on the scripted model on their own ports, so no target here makes a real model call unless
# APPROVED_REAL_CALLS=<n> is set.
.PHONY: usecase-watch usecase-pick quarantine usecase-extract usecase-add usecase-update usecase-run usecase-index usecase-test usecase-report usecase-list usecase-show usecase-coverage usecase-new usecase-runner-test usecase-reset usecase-lint

# Each run picks free ports and creates its own database (ops_usecase_r<pid>_<hex>), dropped when it ends, so runs
# from different sessions never collide. OPS_USECASE_{AGENTS,TOOLS,MODELS,CONSOLE}_PORT and OPS_USECASE_DB set in the
# environment or on the command line are used as given; nothing is defaulted here.

USECASE := node $(ROOT)/scripts/usecase.mjs

# AREA and LAYER reach every recipe here as literal text through the environment, never pasted into it, so a value
# such as `$(shell ...)` or `x; y` cannot run (the same pattern as make/git.mk).
override AREA := $(value AREA)
override LAYER := $(value LAYER)
export AREA LAYER

##@ Use cases

# At most USECASE_SLOTS runs on this Mac at once (each starts its own stack); the rest wait for a slot. The first run
# of a machine fixes the number in /tmp/ops-ai-slots/usecase.cap; a later caller's USECASE_SLOTS cannot raise it
# (scripts/at-most.py), so change it by editing that file, never by passing a larger number.
USECASE_SLOTS ?= 3
usecase-test-run = python3 scripts/at-most.py $(USECASE_SLOTS) usecase -- $(USECASE)
# ENV=staging runs the use cases the Deployed column marks safe (any layer their row lists) against your staging app (STG_APP from
# ~/.config/ops-ai/staging.env), signed in as the role accounts in staging-roles.env (make env-pull fetches both files
# from your secrets manager; optional). The guard in the runner and lib/deployed_guard.py refuse any other host.
usecase-env = $(if $(filter staging,$(ENV)),. $(ROOT)/deploy/fly/stg_env.sh; OPS_ENV=staging OPS_USECASE_STAGING_HOST=$$STG_APP.fly.dev OPS_USECASE_BASE_URL=https://$$STG_APP.fly.dev )
# FRESH=1 or FRESH=0 per service before a local run, so a hand-back can quote what the running stack served
# (scripts/stack.sh head-fresh; OPS_REQUIRE_FRESH=1 refuses). Staging runs skip it.
usecase-fresh = $(if $(filter staging,$(ENV)),,bash $(STACK) head-fresh && )
usecase-test: ## Run use cases: make usecase-test UC=<id> LAYER=api|sdk|cli|ui (both optional; needs make db-up); a script on client()/scratch() runs against the stack `make up` started (ENV=local, default); ENV=staging runs one marked safe, on any layer it lists, against staging as its role accounts, creating and deleting its own data
	@$(call files_only_refuse,box-uc)
	@$(usecase-fresh)$(usecase-env)$(usecase-test-run) test $(if $(UC),--uc $(UC)) $${LAYER:+--layer "$$LAYER"}

# A watched run: the use case's own fresh stack listens where the standing stack does at this OPS_PORT_OFFSET, so the
# port mapping a person already has carries it. Every stack port make/env.mk defines is handed to the runner under its
# own name (OPS_AGENTS_PORT as OPS_USECASE_AGENTS_PORT); there is no list of ports here. The runner refuses while
# anything holds one of them (packages/usecase-runner/src/watch.ts) and never stops a stack itself.
# A stopped kept run closes its page, stops its stack and drops its database before the slot wrapper may kill it
# (scripts/at-most.py). The stack's stop takes about 31 s at worst (each wait in the harness's clean-up at its limit).
USECASE_KEEP_GRACE_S ?= 40
usecase-watch-ports = $(foreach v,$(filter-out OPS_USECASE_%,$(filter OPS_%_PORT,$(.VARIABLES))),$(patsubst OPS_%,OPS_USECASE_%,$(v))='$($(v))')
usecase-watch: ## Watch one ui use case from another machine: its own stack on the standing stack's ports, in the Chrome already running at OPS_USECASE_CHROME_URL (default http://127.0.0.1:<3022 + offset>): make usecase-watch UC=<id> LAYER=ui [KEEP=1 holds stack, database and page until Ctrl-C, 30 minutes at most]
	@$(call files_only_refuse,box-uc)
	@$(usecase-watch-ports) OPS_USECASE_CHROME_URL="$${OPS_USECASE_CHROME_URL:-http://127.0.0.1:$(call port,3022)}" \
	  OPS_USECASE_KEEP='$(filter 1,$(KEEP))' OPS_USECASE_WATCH_LOCK='$(OPS_RUN_DIR)/usecase-watch.pid' \
	  $(if $(filter 1,$(KEEP)),OPS_SLOT_GRACE_S=$(USECASE_KEEP_GRACE_S)) \
	  $(usecase-test-run) watch --uc '$(UC)' --layer "$${LAYER:-ui}"

usecase-batch: ## Run a list of use cases in parallel, USECASE_SLOTS at a time: make usecase-batch UCS="uc-013:ui uc-607:api uc-590" (id or id:layer; one log each under .logs/usecases/batch/)
	@$(call files_only_refuse,box-uc)
	@$(usecase-fresh)python3 scripts/usecase_batch.py --slots $(USECASE_SLOTS) $(UCS)

usecase-extract: ## A use case page's code as one file per tab (Python, TypeScript, CLI) under .logs/usecases/pages/: make usecase-extract UC=<id>
	@$(USECASE) extract $(UC)

usecase-report: ## Each use case's stories, works or broken, from its latest runs: make usecase-report UC=<id> (all with stories when unset)
	@$(USECASE) report $(if $(UC),--uc $(UC))

# BRANCH and WHERE reach the recipe as literal text, like AREA and LAYER, but only for this target: other targets read BRANCH.
usecase-list: override BRANCH := $(value BRANCH)
usecase-list: override WHERE := $(value WHERE)
usecase-list: export LIST_BRANCH := $(value BRANCH)
usecase-list: export LIST_WHERE := $(value WHERE)
usecase-list: ## Each use case's last run, its age and where it ran: make usecase-list [AREA=agents] [LAYER=ui] [BRANCH=all|<branch>] [WHERE=local|<host>]
	@$(USECASE) list $${AREA:+"$$AREA"} $${LAYER:+--layer "$$LAYER"} $${LIST_BRANCH:+--branch "$$LIST_BRANCH"} $${LIST_WHERE:+--where "$$LIST_WHERE"}

usecase-show: ## One use case and its script per layer: make usecase-show UC=<id>
	@$(USECASE) show $(UC)

usecase-coverage: ## Scripts per layer for a service: make usecase-coverage SERVICE=agents-service (all when unset)
	@$(USECASE) coverage $(SERVICE)

usecase-new: ## Register a use case: make usecase-new SERVICE=<service> TITLE="<title>"
	@$(USECASE) new $(SERVICE) "$$TITLE"

usecase-lint: ## Lint every use case: layout, doc-grade tabs, a check that can fail, red evidence (LEDGER=<ledger.json> adds it); DEPLOYED=1 lists which api scripts may run on staging
	@python3 scripts/check_usecases.py $(if $(LEDGER),--ledger $(LEDGER)) $(if $(DEPLOYED),--deployed)

usecase-reset: ## Drop runner-made use-case databases, including ones a killed run left (a pinned OPS_USECASE_DB is yours)
	@printf '%s\n' "SELECT format('DROP DATABASE %I WITH (FORCE)', datname) FROM pg_database WHERE datname ~ '^ops_usecase(_isolated|_r[0-9]+_[0-9a-f]{6})?$$'" '\gexec' \
	  | $(DB_COMPOSE) exec -T postgres psql -U ops -d postgres -q

usecase-runner-test: ## Type-check and test packages/usecase-runner
	pnpm --filter @ops-ai/usecase-runner verify

usecase-pick: ## The use cases CI runs for a change, from the file-to-use-case map: make usecase-pick [BASE=origin/develop] [HEAD=HEAD]
	@python3 scripts/ci_usecases.py pick --base "$$(git merge-base "$${BASE:-origin/develop}" $(or $(HEAD),HEAD))" --head $(or $(HEAD),HEAD)

quarantine: ## Flaky use cases CI runs but does not gate on: make quarantine | quarantine ADD=uc-12[:layer] OWNER=<name> UNTIL=YYYY-MM-DD WHY=<reason> ISSUE=<GitHub issue number> | quarantine REMOVE=uc-12 | quarantine CHECK=1
	@if [ -n "$(ADD)" ]; then python3 scripts/quarantine.py add "$(ADD)" --owner "$(OWNER)" --until "$(UNTIL)" --why "$(WHY)" --issue "$(ISSUE)"; \
	elif [ -n "$(REMOVE)" ]; then python3 scripts/quarantine.py remove "$(REMOVE)"; \
	elif [ -n "$(CHECK)" ]; then python3 scripts/quarantine.py check; \
	else python3 scripts/quarantine.py list; fi

uc-impacted: ## The core UI use cases plus the ones the change since BASE touches, run by WORKERS exports that share the list, one summary line each: make uc-impacted [BASE=origin/develop] [MAX=8] [WORKERS=4 when free memory is above 30%, else 2] [UC_IDS="uc-1 uc-2"] [VERBOSE=1]
	@python3 scripts/uc_impacted.py --base "$${BASE:-origin/develop}" $(if $(MAX),--max $(MAX))
	@ids="$(UC_IDS)"; [ -n "$$ids" ] || ids="$$(python3 scripts/uc_impacted.py --base "$${BASE:-origin/develop}" $(if $(MAX),--max $(MAX)) --ids)"; \
	  free=$$(memory_pressure -Q 2>/dev/null | grep -o '[0-9]*%' | tr -d %); n=$(WORKERS); \
	  [ -n "$$n" ] || { if [ "$${free:-0}" -gt 30 ]; then n=4; else n=2; fi; }; echo "workers: $$n (free memory $${free:-unknown}%)"; \
	  out=$${UC_OUT:-$$(mktemp -d "$${TMPDIR:-/tmp}/uc-impacted.XXXXXX")}; mkdir -p "$$out"; \
	  pids=""; k=0; while [ $$k -lt $$n ]; do \
	    OPS_PLUGINS_REPO="$${OPS_PLUGINS_REPO:-$(abspath $(STACK_HOME)/../ops-ai-plugins)}" OPS_EVIDENCE_DIR="$$out/evidence" QA_RUNNER=1 VERIFY_RUN="python3 scripts/uc_shard.py $$out $$ids" scripts/verify-head.sh > "$$out/worker$$k.log" 2>&1 & pids="$$pids $$!"; k=$$((k + 1)); done; \
	  rc=0; for p in $$pids; do wait $$p || rc=1; done; \
	  python3 scripts/uc_impacted.py --summary "$$out" $(if $(VERBOSE),--verbose); r=$$?; [ $$rc -eq 0 ] && [ $$r -eq 0 ]

usecase-add: ## Add a use case: make usecase-add AREA=agents TITLE="Chat with an agent" [LAYERS=api,sdk,cli]
	@$(USECASE) add "$$AREA" "$$TITLE" $(if $(LAYERS),--layers $(LAYERS))

usecase-update: ## Where a use case's doc and scripts are, and the steps changed since its last green run: make usecase-update UC=<id>
	@$(USECASE) update $(UC)

usecase-run: ## Run one use case with each step in plain words: make usecase-run UC=<id> [LAYER=api|sdk|cli|ui]
	@$(call files_only_refuse,box-uc)
	@$(usecase-fresh)$(usecase-test-run) run $(UC) $${LAYER:+"$$LAYER"}

usecase-index: ## Rebuild docs/usecases/index.md from the registry and docs
	@$(USECASE) index
