# Warm cloud boxes: a Fly Sprite that holds its own checkout and its own running stack, served at its own address.
# scripts/sprite-lane.sh does the work; scripts/box-setup.sh runs inside the box. Design: docs/architecture/cloud-boxes.md.
# The recipes read NAME, BRANCH, ROUTES and the rest from the environment (make exports what the caller typed), never as
# $(NAME): a pasted value is shell text, so a quote in it would run the rest in the caller's shell.
# FLAGS= and RISK_SOURCE= are handed to sprite-lane.sh as OPS_FLAGS and OPS_RISK_SOURCE on every verb that sets up or
# walks a box, empty when not typed, so the caller's own OPS_FLAGS (make/env.mk exports .env) never reaches a box.
# They are not exported: make expands an exported variable, so `$(shell ...)` in a typed value would run here. The
# recipe reads the raw text with $(value ...), single-quoted; sprite-lane.sh refuses anything but flag characters.
unexport FLAGS RISK_SOURCE
box_flags = env OPS_FLAGS='$(subst ','\'',$(value FLAGS))' OPS_RISK_SOURCE='$(subst ','\'',$(value RISK_SOURCE))'

.PHONY: box-up box-url box-status box-check box-sleep box-stop box-reset box-base box-branch box-usecases box-lock box-unlock box-lock-status box-secrets-token box-walk qa-batch

##@ Cloud boxes (NAME=ops-ai-box-1; the verbs that drive a box take its lock for OWNER=, default <user>@<checkout folder>)

box-up: ## Create the box if it is missing, else wake it, and set the stack up in it (BRANCH=main) [refused while the box is held by another owner or busy]
	@[ -n "$${NAME:-}" ] || { echo "make box-up: name the box, e.g. NAME=ops-ai-box-1"; exit 2; }
	@$(box_flags) bash $(ROOT)/scripts/sprite-lane.sh up "$$NAME" $${BRANCH:+"$$BRANCH"}

box-url: ## Print the one-time link that opens the box in a browser
	@[ -n "$${NAME:-}" ] || { echo "make box-url: name the box, e.g. NAME=ops-ai-box-1"; exit 2; }
	@bash $(ROOT)/scripts/sprite-lane.sh url "$$NAME"

box-status: ## Awake (running or warm) or asleep (cold), the branch, and the stack's health; does not wake a sleeping box
	@[ -n "$${NAME:-}" ] || { echo "make box-status: name the box, e.g. NAME=ops-ai-box-1"; exit 2; }
	@bash $(ROOT)/scripts/sprite-lane.sh status "$$NAME"

box-check: ## Headless through the public address: gate, link, sign-in, chat, API
	@[ -n "$${NAME:-}" ] || { echo "make box-check: name the box, e.g. NAME=ops-ai-box-1"; exit 2; }
	@bash $(ROOT)/scripts/sprite-lane.sh check "$$NAME"

box-sleep: ## Close sessions and wait until the box is cold (a few minutes); the stack keeps running inside it for an instant wake [refused while the box is held by another owner or busy]
	@[ -n "$${NAME:-}" ] || { echo "make box-sleep: name the box, e.g. NAME=ops-ai-box-1"; exit 2; }
	@bash $(ROOT)/scripts/sprite-lane.sh sleep "$$NAME"

box-stop: ## Stop the app and the side services as well, then wait until the box is cold [refused while the box is held by another owner or busy]
	@[ -n "$${NAME:-}" ] || { echo "make box-stop: name the box, e.g. NAME=ops-ai-box-1"; exit 2; }
	@bash $(ROOT)/scripts/sprite-lane.sh stop "$$NAME"

box-reset: ## Fresh main (or BRANCH=) and the database back to the seeded state [refused while the box is held by another owner or busy]
	@[ -n "$${NAME:-}" ] || { echo "make box-reset: name the box, e.g. NAME=ops-ai-box-1"; exit 2; }
	@$(box_flags) bash $(ROOT)/scripts/sprite-lane.sh reset "$$NAME" $${BRANCH:+"$$BRANCH"}

box-base: ## Build develop on the box once and save it as the box's base checkpoint (FORCE=1 rebuilds; skipped while the lockfiles are unchanged) [refused while the box is held by another owner or busy]
	@[ -n "$${NAME:-}" ] || { echo "make box-base: name the box, e.g. NAME=ops-ai-box-1"; exit 2; }
	@$(box_flags) bash $(ROOT)/scripts/sprite-lane.sh base "$$NAME"

box-branch: ## Restore the base checkpoint and bring BRANCH up on it (an incremental install, not a fresh one); FLAGS= and RISK_SOURCE= set the box's install flags (e.g. FLAGS=risk_area RISK_SOURCE=stored), none when empty [refused while the box is held by another owner or busy]
	@[ -n "$${NAME:-}" ] && [ -n "$${BRANCH:-}" ] || { echo "make box-branch: name the box and the branch, e.g. NAME=ops-ai-box-1 BRANCH=feat/x"; exit 2; }
	@$(box_flags) bash $(ROOT)/scripts/sprite-lane.sh branch "$$NAME" "$$BRANCH"

box-usecases: ## Run use cases in the box on BRANCH (default develop), UC= and LAYER= optional, APPROVED_REAL_CALLS=<n> for real model calls (the model key comes through the box's token, make box-secrets-token), CONVERTER=1 to run the document converter worker for use cases that convert decks and Word pages (installs LibreOffice on the box when missing); the run starts detached on the box and is followed with short polls (ended as failed after BOX_RUN_LIMIT seconds, default 43200; refused with the id of a run already going), its id is printed first and ATTACH=<id> follows a run that is already going; logs land in .logs/usecases/
	@[ -n "$${NAME:-}" ] || { echo "make box-usecases: name the box, e.g. NAME=ops-ai-box-1"; exit 2; }
	@if [ -n "$${ATTACH:-}" ]; then $(box_flags) bash $(ROOT)/scripts/sprite-lane.sh usecases "$$NAME" --attach "$$ATTACH"; \
	else $(box_flags) bash $(ROOT)/scripts/sprite-lane.sh usecases "$$NAME" "$${BRANCH:-develop}" "$${UC:-}" "$${LAYER:-}"; fi

box-walk: ## Walk console routes inside the box against its own console (dev sign-in works there): make box-walk NAME=ops-ai-box-1 ROUTES="/work /tools" [AS=admin,member] [WIDTHS=1440,390] [OWNER=] [FLAGS=risk_area] [RISK_SOURCE=stored]; the flags are set on the box first (none when empty) and its stack restarts when they change; screenshots and report land in .logs/agents/ [refused while the box is held by another owner or busy]
	@[ -n "$${NAME:-}" ] && [ -n "$${ROUTES:-}" ] || { echo "make box-walk: name the box and the routes, e.g. NAME=ops-ai-box-1 ROUTES=/work"; exit 2; }
	@$(box_flags) bash $(ROOT)/scripts/sprite-lane.sh walk "$$NAME" "$$ROUTES" "$${AS:-admin,member}" "$${WIDTHS:-1440,390}"

box-secrets-token: ## Give the box its own read-only secrets token (SECRETS_PROJECT/SECRETS_CONFIG, default ops-ai/dev, named after the box) in ~/box/secrets-token; never printed; revokes its older ones first; needs OPS_BOX_TOKEN_CMD, OPS_BOX_TOKEN_REVOKE_CMD and OPS_BOX_SECRETS_RUN
	@[ -n "$${NAME:-}" ] || { echo "make box-secrets-token: name the box, e.g. NAME=ops-ai-box-1"; exit 2; }
	@bash $(ROOT)/scripts/box-secrets-token.sh "$$NAME"

box-lock: ## Hold the box for OWNER= across several runs; refused while another owner holds it (a lock over 45 minutes old is taken over; up, reset, branch, base, stop, sleep and walk are refused while it is held, a run is going, the qa batch holds the box or use cases are running)
	@[ -n "$${NAME:-}" ] || { echo "make box-lock: name the box, e.g. NAME=ops-ai-box-1 [OWNER=builder-roles]"; exit 2; }
	@bash $(ROOT)/scripts/sprite-lane.sh lock "$$NAME"

box-unlock: ## Give the box back; only the OWNER= that holds it can
	@[ -n "$${NAME:-}" ] || { echo "make box-unlock: name the box, e.g. NAME=ops-ai-box-1 [OWNER=builder-roles]"; exit 2; }
	@bash $(ROOT)/scripts/sprite-lane.sh unlock "$$NAME"

box-lock-status: ## Each box's lock: who holds it, its age, STALE past BOX_LOCK_STALE (default 2700 s), or free; NAME=<box> for one
	@bash $(ROOT)/scripts/sprite-lane.sh lock-status $${NAME:+"$$NAME"}

qa-batch: ## One evidence run for every ready pull request (open, not draft, into develop, ci-ok green): merge them on a throwaway box branch, run the api use cases and the touched ui ones once, attribute reds, comment each PASS; make qa-batch [BOX=ops-ai-box-1] [PRS="12 14"] [DRY=1 prints the comments, posts none]; a run cut off from this session keeps going on the box: make box-usecases NAME=<box> ATTACH=<id>
	@python3 $(ROOT)/scripts/qa_batch.py --box $(or $(BOX),ops-ai-box-1) $(if $(PRS),--prs "$(PRS)") $$(test "$${DRY:-}" = 1 && echo --dry)
