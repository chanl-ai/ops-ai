# Git in commands a person can read: commit named files with the checks, and review a branch on the one stack.
# scripts/git-rules.py refuses only what loses work or skips review (stash, hard reset, clean, --no-verify, pushes to main).
#
#   make commit FILES='a.py b.md' MSG='fix(tools): fill query placeholders' CHANGELOG=query-placeholders [BODY='why; what ran']
#   make unstage FILES='a.py'          take files out of the shared index, keeping every line in the working tree
#   make whats-mine FILES='a.py'       show what would be committed for these files, against HEAD
#   make git-rules                     list the rules and check them

#   make my-hunks FILE=docs/usecases/README.md > mine.patch     then delete the hunks that are not yours
#   make commit-hunks PATCH=mine.patch MSG='docs(x): add uc-588 row' CHANGELOG=plugin-sign-in

.PHONY: commit unstage whats-mine git-rules my-hunks commit-hunks

# How these recipes receive their inputs (GNU Make 3.81 is the stock make on macOS):
# - `target: export VAR` is read by 3.81 as a prerequisite named export, so the recipe never runs; the inputs are
#   exported once, here.
# - make expands a command-line variable when it builds a recipe's environment, so `MSG='x$(shell ...)'` would run the
#   shell before the recipe starts. `$(value ...)` is not scanned again, so each input is stored again as literal text.
#   An override variable is not exported on its own, which is why every one of them is exported below.
# - A recipe that starts bash runs `env -u BASH_ENV -u ENV bash`: bash reads those files before the script's first line,
#   and `make X BASH_ENV=f` puts BASH_ENV in the recipe's environment.
override MSG := $(value MSG)
override BODY := $(value BODY)
override CHANGELOG := $(value CHANGELOG)
override FILES := $(value FILES)
override NOFIX := $(value NOFIX)
override PATCH := $(value PATCH)
export MSG BODY CHANGELOG FILES NOFIX PATCH

# FILE is read by one target only, so it is kept literal and exported only when given: an empty FILE in every other
# recipe's environment would reach the scripts that read it.
ifneq ($(origin FILE),undefined)
override FILE := $(value FILE)
export FILE
endif

my-hunks: ## Print FILE's changes against HEAD as a patch, to keep only your own hunks before commit-hunks
	@[ -n "$$FILE" ] || { echo "make my-hunks: name the file, e.g. FILE='docs/usecases/README.md'" >&2; exit 2; }
	@git diff HEAD -- $$FILE

commit-hunks: ## Commit only the hunks in PATCH onto HEAD (for shared files), with MSG (and CHANGELOG, BODY)
	@[ -n "$$PATCH" ] || { echo "make commit-hunks: give the patch, e.g. PATCH=mine.patch"; exit 2; }
	@[ -n "$$MSG" ] || { echo "make commit-hunks: give a subject, e.g. MSG='docs(x): add a row'"; exit 2; }
	@msg=$$(mktemp "$${TMPDIR:-/tmp}/commit-msg.XXXXXX"); \
	  printf '%s\n' "$$MSG" > "$$msg"; \
	  if [ -n "$$BODY" ]; then printf '\n%s\n' "$$BODY" >> "$$msg"; fi; \
	  if [ -n "$$CHANGELOG" ]; then printf '\nChangelog: %s\n' "$$CHANGELOG" >> "$$msg"; fi; \
	  env -u BASH_ENV -u ENV bash scripts/commit-patch.sh "$$msg" "$$PATCH"; rc=$$?; rm -f "$$msg"; exit $$rc

commit: ## Commit only FILES, with MSG (and CHANGELOG, BODY), through both hooks, from HEAD plus those files
	@[ -n "$$FILES" ] || { echo "make commit: name your files, e.g. FILES='services/x/a.py'"; exit 2; }
	@[ -n "$$MSG" ] || { echo "make commit: give a subject, e.g. MSG='fix(tools): fill query placeholders'"; exit 2; }
	@# The named Python files are linted and formatted as the gate will see them (named paths, so examples/ too), which
	@# is what refused most commits; NOFIX=1 leaves them as they are. The gate itself is unchanged.
	@# Values are read from the environment ($$MSG, $$FILES), never pasted into the recipe, so a quote or backtick in a
	@# message cannot run as shell text; the gateway hook relies on that. The commit is also one line in the push log.
	@if [ -z "$$NOFIX" ]; then py=$$(for f in $$FILES; do [ -f "$$f" ] && echo "$$f"; done | grep '\.py$$'); \
	  if [ -n "$$py" ]; then $(ROOT)/.venv/bin/ruff check --fix --quiet $$py || true; $(ROOT)/.venv/bin/ruff format --quiet $$py; fi; fi
	@if printf '%s' "$$MSG$$BODY" | grep -qiE 'claude-session|claude\.ai|co-authored-by:[[:space:]]*claude'; then echo "make commit: the message carries a Claude-Session trailer, a claude.ai link or a Claude co-author line"; exit 1; fi
	@msg=$$(mktemp "$${TMPDIR:-/tmp}/commit-msg.XXXXXX"); \
	  printf '%s\n' "$$MSG" > "$$msg"; \
	  if [ -n "$$BODY" ]; then printf '\n%s\n' "$$BODY" >> "$$msg"; fi; \
	  if [ -n "$$CHANGELOG" ]; then printf '\nChangelog: %s\n' "$$CHANGELOG" >> "$$msg"; fi; \
	  env -u BASH_ENV -u ENV bash scripts/commit-paths.sh "$$msg" $$FILES; rc=$$?; rm -f "$$msg"; \
	  if [ $$rc -eq 0 ] && [ -f "$(HUB)/scripts/gateway/gw.sh" ]; then env -u BASH_ENV -u ENV bash $(HUB)/scripts/gateway/gw.sh log commit; fi; exit $$rc

unstage: ## Take FILES out of the shared index; the working files keep every line
	@[ -n "$$FILES" ] || { echo "make unstage: name the files, e.g. FILES='a.py'"; exit 2; }
	@git restore --staged -- $$FILES && echo "unstaged: $$FILES"

whats-mine: ## Show what `make commit FILES=…` would commit, against HEAD
	@[ -n "$$FILES" ] || { echo "make whats-mine: name the files, e.g. FILES='a.py'"; exit 2; }
	@git status --short -- $$FILES; git diff HEAD --stat -- $$FILES; git diff HEAD -- $$FILES

git-rules: ## Print the git rules for the shared tree and check them
	@python3 -c "import importlib.util as u; s=u.spec_from_file_location('r','scripts/git-rules.py'); m=u.module_from_spec(s); s.loader.exec_module(m); [print('-', w, '\n  instead:', i) for _, w, i in m.RULES]"
	@python3 scripts/git-rules.py --self-test

# One stack per machine: a branch is reviewed in one reusable worktree beside the main checkout, and the stack runs from
# there on the usual ports (console :3016), so the branch you build on never moves. `make up` in your checkout moves
# the stack back. The review worktree is detached at origin/BRANCH, so any branch can be reviewed, including one that is
# checked out somewhere else.
#   make review BRANCH=feat/apps-salesforce
.PHONY: review builder-watch review-dry-run
REVIEW_DIR ?= $(STACK_HOME)-review

# REPO is any checkout of this repository; from an export (which has no git history) name it, or the check cannot tell
# which folders are checkouts. ARGS never redirects make to another folder.
REPO ?= $(STACK_HOME)

review-dry-run: ## A read-only dry run in a `git archive` export: make review-dry-run EXPORT=<dir> ARGS='up OPS_PORT_OFFSET=400' [REPO=<checkout>]; refuses a checkout or a clone
	@[ -n "$(EXPORT)" ] || { echo "review-dry-run: give EXPORT=<dir>, a git archive export (git archive HEAD | tar -x -C <dir>)"; exit 2; }
	@case " $(ARGS) " in *" -C "*|*" -C"[!\ ]*|*" --directory"*|*" -f "*|*" --file"*|*" --makefile"*) echo "review-dry-run: ARGS may not move make to another folder or makefile"; exit 2;; esac
	@python3 $(ROOT)/scripts/in_export_only.py --repo "$(REPO)" "$(EXPORT)"
	@$(MAKE) -n -C "$(EXPORT)" $(ARGS)

review: ## Check BRANCH out from origin into the review worktree and run the stack from it, restarting only what changed
	@[ -n "$(BRANCH)" ] || { echo "make review: name the branch, e.g. BRANCH=feat/apps-salesforce"; exit 2; }
	git -C "$(STACK_HOME)" fetch -q origin "+refs/heads/$(BRANCH):refs/remotes/origin/$(BRANCH)"
	@if [ ! -e "$(REVIEW_DIR)/.git" ]; then \
	  git -C "$(STACK_HOME)" worktree add -q --detach "$(REVIEW_DIR)" "origin/$(BRANCH)"; \
	elif [ -n "$$(git -C "$(REVIEW_DIR)" status --porcelain --untracked-files=no)" ]; then \
	  echo "make review: $(REVIEW_DIR) has uncommitted changes, which a checkout would carry onto $(BRANCH); commit or remove them there"; exit 1; \
	else \
	  git -C "$(REVIEW_DIR)" checkout -q --detach "origin/$(BRANCH)"; \
	fi
	@# The worktree reads its own .env, as every checkout does; it starts as a copy of the main checkout's.
	@for f in .env .devcontainer/.env.local; do \
	  if [ -f "$(STACK_HOME)/$$f" ] && [ ! -e "$(REVIEW_DIR)/$$f" ]; then cp -p "$(STACK_HOME)/$$f" "$(REVIEW_DIR)/$$f"; fi; \
	done
	@$(MAKE) -s -C "$(REVIEW_DIR)" install
	@$(MAKE) -C "$(REVIEW_DIR)" up
	@echo "review: $(BRANCH) at $$(git -C "$(REVIEW_DIR)" rev-parse --short HEAD) on http://localhost:$(OPS_CONSOLE_PORT), run from $(REVIEW_DIR)"

builder-watch: ## Every worktree under ops-ai-worktrees: last commit age, uncommitted files, a process in it; stalled = 30 min, changes, no process (WATCH=<seconds> prints only changes; exit 1 on a stalled one)
	@env -u BASH_ENV -u ENV bash $(ROOT)/scripts/builder-watch.sh $(if $(WATCH),--watch $(WATCH))

.PHONY: lane-close
lane-close: ## The builder's last step after its pull request merged: refuses commits on no remote and what the planning checkout's worktree-cleanup.sh refuses (kept list, files, processes, container mounts), then stops BRANCH's preview, removes the tree (no --force) with its stack volumes, deletes the local branch if merged, drops its lanes.tsv rows
	@test -n "$(BRANCH)" || { echo "usage: make lane-close BRANCH=<branch>"; exit 2; }
	@LANE_PREVIEW="$(PREVIEW)" env -u BASH_ENV -u ENV bash $(ROOT)/scripts/lane-close.sh "$(BRANCH)"

.PHONY: lane
lane: ## One tree per item under ops-ai-worktrees, named after BRANCH (new off origin/develop; a branch another tree holds is refused; at most 6 open trees, scratch ones included, the seventh refused naming the six), the tree's own .venv (uv sync --frozen in it; an older lane's link to the shared one is converted at its next make lane, or by scripts/lane.sh venv BRANCH) and the tree's own pnpm install unless a stamp of a successful one and its own next are there (refused while something runs in the tree), the lane written to .git/lanes.tsv
	@test -n "$(LANE)" -a -n "$(BRANCH)" || { echo "usage: make lane LANE=<lane> BRANCH=<type>/<scope>-<what-changed>"; exit 2; }
	@env -u BASH_ENV -u ENV bash $(ROOT)/scripts/lane.sh "$(LANE)" "$(BRANCH)"
