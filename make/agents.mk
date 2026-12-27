# The agent scripts (scripts/agents/): the repeatable part of a review, a test audit, a browser walk and the finder
# scorecard, run before an agent reads anything. Every path and command they use comes from .claude/project-profile.md.
.PHONY: agent-affected-usecases agent-review-context agent-test-audit agent-ui-walk agent-canary agent-canary-score agent-scripts-test agent-handback-check local-verify lane-review lane-review-status walk-log

##@ Agent scripts

AGENT_OUT ?= .logs/agents

agent-review-context: ## One bundle for a reviewer: diff stat, files by layer with their docs, tests, new public surface, checks: make agent-review-context [BASE=origin/develop]
	@python3 scripts/agents/review_context.py --base "$${BASE:-origin/develop}" --out $(AGENT_OUT)/review-context.md

agent-test-audit: db-up ## Test effectiveness on the changed lines (mutation score, tests that cannot fail, failure modes with no test): make agent-test-audit [BASE=origin/develop] [DESIGN=docs/design/<area>/<topic>.md] [PATHS="…"]
	@python3 scripts/agents/test_audit.py --base "$${BASE:-origin/develop}" $(if $(DESIGN),--design $(DESIGN)) $(if $(PATHS),--paths $(PATHS)) --out $(AGENT_OUT)/test-audit.md

# The walks' roles: dev.mk sets AS to admin for the api target, so an AS that came from a makefile means none was given.
WALK_AS = $(if $(filter file,$(origin AS)),admin$(comma)member,$(AS))

agent-ui-walk: ## Screenshots and findings per route, role and width on any console, printing only failing pages and one summary line: make agent-ui-walk ROUTES="/knowledge /tools" [AS=admin,member] [WIDTHS=1440,390] [STATES=1] [ORIGIN=<url>] [ROLES_ENV=<file>] [VERBOSE=1] [LAYOUT=1: also touching sections, raw values and tab strips with no fade] [THEME=dark]
	@[ -n "$(ROUTES)" ] || { echo "make agent-ui-walk: name the routes, e.g. ROUTES='/knowledge /tools'" >&2; exit 2; }
	@$(if $(ORIGIN),:,bash $(STACK) head-fresh)
	@node scripts/agents/ui_walk.mjs --routes $(ROUTES) --as $(WALK_AS) $(if $(WIDTHS),--widths $(WIDTHS)) $(if $(STATES),--states) $(if $(LAYOUT),--layout) $(if $(THEME),--theme $(THEME)) $(if $(ORIGIN),--origin $(ORIGIN)) $(if $(ROLES_ENV),--roles-env $(ROLES_ENV)) $(if $(VERBOSE),--verbose) --out $(AGENT_OUT)/ui-walk

local-verify: ## Run the checks for this branch's diff locally (the box gate reads ci-ok or ci-local, not this): make local-verify [ROUTES="/knowledge /tools"] (ROUTES required for a console diff; walks 1440 and 390 wide)
	@python3 scripts/local_verify.py run $(if $(BASE),--base $(BASE)) $(if $(ROUTES),--routes $(ROUTES))

# make expands a command-line variable when it builds a recipe's environment, so SHA='x$(shell ...)' would run the shell
# before the recipe starts. `$(value ...)` is not scanned again, so each input is stored as literal text and exported
# (git.mk has the same block). Each is exported only when given: an empty TREE in every other recipe's environment would
# reach the scripts that read it.
ifneq ($(origin SHA),undefined)
override SHA := $(value SHA)
export SHA
endif
ifneq ($(origin RESULT),undefined)
override RESULT := $(value RESULT)
export RESULT
endif
ifneq ($(origin JOURNEY),undefined)
override JOURNEY := $(value JOURNEY)
export JOURNEY
endif
ifneq ($(origin TREE),undefined)
override TREE := $(value TREE)
export TREE
endif

walk-log: ## Log one walk line (walk <sha9> clean|dirty pass|fail <journey>) in the shared store the pre-push hook and pr-ship read: make walk-log SHA=<commit> RESULT=pass|fail JOURNEY=<id> [TREE=<dir at that commit>]
	@[ -n "$${SHA:-}" ] && [ -n "$${RESULT:-}" ] && [ -n "$${JOURNEY:-}" ] || { echo "make walk-log: name SHA, RESULT (pass|fail) and JOURNEY, e.g. make walk-log SHA=<commit> RESULT=pass JOURNEY=agents-build" >&2; exit 2; }
	@env -u BASH_ENV -u ENV python3 -I scripts/walk_log.py log --sha "$$SHA" --result "$$RESULT" --journey "$$JOURNEY" $${TREE:+--tree "$$TREE"}

agent-affected-usecases: ## The use cases to run for a change, with layers, and the changed files none covers: make agent-affected-usecases [BASE=origin/develop] [HEAD=HEAD]
	@python3 scripts/agents/affected_usecases.py "$${BASE:-origin/develop}" $(or $(HEAD),HEAD)

agent-canary: ## Plant known bugs on a throwaway branch for a finder to look for; the answer key stays in $(AGENT_OUT)/canary-keys: make agent-canary [COUNT=6] [SEED=n]
	@python3 scripts/agents/seed_canaries.py plant --count $(or $(COUNT),6) $(if $(SEED),--seed $(SEED)) --key-dir $(AGENT_OUT)/canary-keys

agent-canary-score: ## Score a finder's report against a canary key: make agent-canary-score REPORT=findings.md KEY=$(AGENT_OUT)/canary-keys/<branch>.json
	@python3 scripts/agents/seed_canaries.py score --report $(REPORT) --key $(KEY)

agent-handback-check: ## A builder's last step, run from the main checkout; the lane's tree stays: fails while the tree on BRANCH is dirty or unpushed, BRANCH is not on origin or its preview runs: make agent-handback-check BRANCH=feat/x
	@[ -n "$(BRANCH)" ] || { echo "make agent-handback-check: name the branch, e.g. BRANCH=feat/x" >&2; exit 2; }
	@python3 scripts/agents/handback_check.py --branch $(BRANCH)

lane-review: ## The one review of a change, before the push: a fresh reviewer (LANE_REVIEW_MODEL, default sonnet) sees only the diff against origin/develop; PASS writes a record for the head sha, CHANGES exits 1, a third run without a PASS exits 2
	@python3 scripts/lane_review.py review

lane-review-status: ## After the push: write the `review` commit status on the head sha when its lane-review PASS record exists; DRY=1 prints the call
	@python3 scripts/lane_review.py status $${DRY:+--dry}

agent-scripts-test: ## Every agent script's own red and green cases
	python3 scripts/agents/review_context.py --self-test
	python3 scripts/agents/seed_canaries.py --self-test
	node scripts/agents/ui_walk.mjs --self-test
	python3 scripts/agents/test_audit.py --self-test
	python3 scripts/agents/affected_usecases.py --self-test
	python3 scripts/qa_batch.py --self-test
	cd scripts/agents && uv run --no-project --with pytest python -m pytest -q test_handback_check.py
