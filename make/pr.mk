# Pull request and merge queue checks that release, QA and builder sessions repeat all day (scripts/pr_status.py).
# Read-only except `queue` and `relabel`. Each call checks once and never waits.
.PHONY: pr-state pr-gate qa-preflight queue-why queue relabel same-patch prs-since stg-has stg-sha

##@ Pull requests

pr-state: ## One line per PR: state, draft/ready, head, ci-ok, labels, queue position, how far its base lags develop, files (N="324 325")
	@python3 $(ROOT)/scripts/pr_status.py state "$$N"

pr-gate: ## QA entry check for one PR: pr-state, age of the last develop merge, usecases and ci-ok with run id, each failing use case's first FAIL line (PR=)
	@python3 $(ROOT)/scripts/pr_status.py gate "$$PR"

qa-preflight: ## Same as pr-gate (PR=)
	@python3 $(ROOT)/scripts/pr_status.py gate "$$PR"

queue-why: ## Why a PR left the merge queue: removal reason, queue commit, each failed check run on it with its first error line (PR=)
	@python3 $(ROOT)/scripts/pr_status.py queue-why "$$PR"

queue: ## Label reviewed and enqueue one PR, once (a reviewed label older than the head is lifted and given again when a verdict names SHA); refuses unless head is SHA, no hold label, ci-ok is green and the head has a review PASS (PR= SHA=)
	@python3 $(ROOT)/scripts/pr_status.py queue "$$PR" "$$SHA"

relabel: ## Remove a reviewed label the head moved past, unless only develop was merged in; prints the head (PR=)
	@python3 $(ROOT)/scripts/pr_status.py relabel "$$PR"

same-patch: ## Print same or different for two commits by git patch-id --stable (A= B=)
	@python3 $(ROOT)/scripts/pr_status.py same-patch "$$A" "$$B"

prs-since: ## One line per PR updated since TIME (UTC): merged or open, labels, ci-ok (TIME=2026-11-28T12:00)
	@python3 $(ROOT)/scripts/pr_status.py prs-since "$$TIME"

stg-has: ## Whether staging's deployed image sha includes a merged PR's merge commit (PR=); reads STG_APP via fly image show
	@python3 $(ROOT)/scripts/pr_status.py stg-has "$$PR"

stg-sha: ## The commit staging runs, on one line with no PR number (the tag of the image fly reports for STG_APP)
	@python3 $(ROOT)/scripts/pr_status.py stg-sha
