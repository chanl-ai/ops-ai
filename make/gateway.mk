# The make-only git gateway: agents push, commit and open or ship pull requests only through make targets, and the
# Claude Code hook make-only-gateway.py denies the raw git push, git commit and gh pr verbs. `make commit` is in git.mk.
# The scripts and the push log that `make push-audit` compares with GitHub live in the shared hub checkout named by
# GW_HUB (set in the agents' environment). Values reach the scripts through the environment, never pasted into shell text.
#
#   make push [DRY=1]                              the current feature branch to origin; never main, develop or release/*
#   make pr-open TITLE='...' BODY_FILE=<file>      leak and attribution checks, then gh pr create
#   make pr-ship PR=<n>                            review check, the local gate, then the merge queue
#   make push-audit [HOURS=24]                     pushes on GitHub with no push-log line

HUB := $(GW_HUB)
GW := env -u BASH_ENV -u ENV bash $(HUB)/scripts/gateway/gw.sh
GW_NEEDS_HUB = test -n "$(HUB)" -a -f "$(HUB)/scripts/gateway/gw.sh" || { echo "make: GW_HUB must name the shared hub checkout that holds scripts/gateway"; exit 2; }

.PHONY: push pr-open pr-ship push-audit

# The inputs of these targets stay literal text, as in git.mk (make expands a command-line variable when it builds a
# recipe's environment, so PR='1$(shell ...)' would run the shell). Each is exported only when given, because an empty
# BASE or DRY in every other recipe's environment would reach the scripts that read them.
ifneq ($(origin PR),undefined)
override PR := $(value PR)
export PR
endif
ifneq ($(origin TITLE),undefined)
override TITLE := $(value TITLE)
export TITLE
endif
ifneq ($(origin BODY_FILE),undefined)
override BODY_FILE := $(value BODY_FILE)
export BODY_FILE
endif
ifneq ($(origin BASE),undefined)
override BASE := $(value BASE)
export BASE
endif
ifneq ($(origin DRY),undefined)
override DRY := $(value DRY)
export DRY
endif
ifneq ($(origin HOURS),undefined)
override HOURS := $(value HOURS)
export HOURS
endif

push: ## Push the current feature branch to origin (refuses main, master, develop, release/*; git hooks run): make push [DRY=1]
	@$(GW_NEEDS_HUB)
	@$(GW) push

pr-open: ## Open a pull request after the leak and attribution checks: make pr-open TITLE='...' BODY_FILE=<file> [BASE=develop]
	@$(GW_NEEDS_HUB)
	@$(GW) pr-open

pr-ship: ## Take a reviewed pull request to the merge queue (ready if draft, local gate, flaky reruns, queue): make pr-ship PR=<n>
	@$(GW_NEEDS_HUB)
	@test -n "$$PR" || { echo "make pr-ship: PR=<n> is required"; exit 2; }
	@env -u BASH_ENV -u ENV bash $(HUB)/scripts/pm/pr-ship.sh "$$PR" && $(GW) log pr-ship "pr=$$PR"

push-audit: ## List pushes on GitHub in the last 24h with no push-log line: make push-audit [HOURS=24]
	@$(GW_NEEDS_HUB)
	@python3 $(HUB)/scripts/gateway/push_audit.py --hours "$${HOURS:-24}"
