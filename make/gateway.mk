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
GW := bash $(HUB)/scripts/gateway/gw.sh
GW_NEEDS_HUB = test -n "$(HUB)" -a -f "$(HUB)/scripts/gateway/gw.sh" || { echo "make: GW_HUB must name the shared hub checkout that holds scripts/gateway"; exit 2; }

.PHONY: push pr-open pr-ship push-audit

push: ## Push the current feature branch to origin (refuses main, master, develop, release/*; git hooks run): make push [DRY=1]
	@$(GW_NEEDS_HUB)
	@$(GW) push

pr-open: ## Open a pull request after the leak and attribution checks: make pr-open TITLE='...' BODY_FILE=<file> [BASE=develop]
	@$(GW_NEEDS_HUB)
	@$(GW) pr-open

pr-ship: ## Take a reviewed pull request to the merge queue (ready if draft, local gate, flaky reruns, queue): make pr-ship PR=<n>
	@$(GW_NEEDS_HUB)
	@test -n "$$PR" || { echo "make pr-ship: PR=<n> is required"; exit 2; }
	@bash $(HUB)/scripts/pm/pr-ship.sh "$$PR" && $(GW) log pr-ship "pr=$$PR"

push-audit: ## List pushes on GitHub in the last 24h with no push-log line: make push-audit [HOURS=24]
	@$(GW_NEEDS_HUB)
	@python3 $(HUB)/scripts/gateway/push_audit.py --hours "$${HOURS:-24}"
