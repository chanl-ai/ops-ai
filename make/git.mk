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

my-hunks: ## Print FILE's changes against HEAD as a patch, to keep only your own hunks before commit-hunks
	@[ -n "$(FILE)" ] || { echo "make my-hunks: name the file, e.g. FILE='docs/usecases/README.md'" >&2; exit 2; }
	@git diff HEAD -- $(FILE)

commit-hunks: ## Commit only the hunks in PATCH onto HEAD (for shared files), with MSG (and CHANGELOG, BODY)
	@[ -n "$(PATCH)" ] || { echo "make commit-hunks: give the patch, e.g. PATCH=mine.patch"; exit 2; }
	@[ -n "$(MSG)" ] || { echo "make commit-hunks: give a subject, e.g. MSG='docs(x): add a row'"; exit 2; }
	@msg=$$(mktemp "$${TMPDIR:-/tmp}/commit-msg.XXXXXX"); \
	  printf '%s\n' "$(MSG)" > "$$msg"; \
	  if [ -n "$(BODY)" ]; then printf '\n%s\n' "$(BODY)" >> "$$msg"; fi; \
	  if [ -n "$(CHANGELOG)" ]; then printf '\nChangelog: %s\n' "$(CHANGELOG)" >> "$$msg"; fi; \
	  bash scripts/commit-patch.sh "$$msg" "$(PATCH)"; rc=$$?; rm -f "$$msg"; exit $$rc

commit: ## Commit only FILES, with MSG (and CHANGELOG, BODY), through both hooks, from HEAD plus those files
	@[ -n "$(FILES)" ] || { echo "make commit: name your files, e.g. FILES='services/x/a.py'"; exit 2; }
	@[ -n "$(MSG)" ] || { echo "make commit: give a subject, e.g. MSG='fix(tools): fill query placeholders'"; exit 2; }
	@# The named Python files are linted and formatted as the gate will see them (named paths, so examples/ too), which
	@# is what refused most commits; NOFIX=1 leaves them as they are. The gate itself is unchanged.
	@if [ -z "$(NOFIX)" ]; then py=$$(for f in $(FILES); do [ -f "$$f" ] && echo "$$f"; done | grep '\.py$$'); \
	  if [ -n "$$py" ]; then $(ROOT)/.venv/bin/ruff check --fix --quiet $$py || true; $(ROOT)/.venv/bin/ruff format --quiet $$py; fi; fi
	@msg=$$(mktemp "$${TMPDIR:-/tmp}/commit-msg.XXXXXX"); \
	  printf '%s\n' "$(MSG)" > "$$msg"; \
	  if [ -n "$(BODY)" ]; then printf '\n%s\n' "$(BODY)" >> "$$msg"; fi; \
	  if [ -n "$(CHANGELOG)" ]; then printf '\nChangelog: %s\n' "$(CHANGELOG)" >> "$$msg"; fi; \
	  bash scripts/commit-paths.sh "$$msg" $(FILES); rc=$$?; rm -f "$$msg"; exit $$rc

unstage: ## Take FILES out of the shared index; the working files keep every line
	@[ -n "$(FILES)" ] || { echo "make unstage: name the files, e.g. FILES='a.py'"; exit 2; }
	@git restore --staged -- $(FILES) && echo "unstaged: $(FILES)"

whats-mine: ## Show what `make commit FILES=…` would commit, against HEAD
	@[ -n "$(FILES)" ] || { echo "make whats-mine: name the files, e.g. FILES='a.py'"; exit 2; }
	@git status --short -- $(FILES); git diff HEAD --stat -- $(FILES); git diff HEAD -- $(FILES)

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

builder-watch: ## Every worktree under ops-ai-worktrees: last commit age, uncommitted files, a process in it, MERGING when a merge is open (AGENT=<id> adds its transcript age); stalled = 30 min, changes, no process (WATCH=<seconds> prints only changes; exit 1 on a stalled one)
	@bash $(ROOT)/scripts/builder-watch.sh $(if $(WATCH),--watch $(WATCH))

.PHONY: lane
lane: ## A worktree for BRANCH off origin/develop under ops-ai-worktrees with its own node_modules and the shared lane venv (its own .venv when uv.lock differs); the lane is written to .git/lanes.tsv
	@test -n "$(BRANCH)" || { echo "usage: make lane BRANCH=<type>/<scope>-<what-changed>"; exit 2; }
	@bash $(ROOT)/scripts/lane.sh "$(BRANCH)"

.PHONY: card-brief lane-start lane-overlap lane-save session-waiters preview-move

card-brief: ## A card in plain text: title, description, acceptance, plan revision, scope, files and the last 5 notes: make card-brief CARD=c-1
	@[ -n "$(CARD)" ] || { echo "usage: make card-brief CARD=c-1"; exit 2; }
	@python3 $(ROOT)/scripts/lane_tools.py brief "$(CARD)"

lane-start: ## A builder's first step: refuses under 15% free memory, claims CARD (stops without a plan), preflight, worktree with its own dependencies, preview stack: make lane-start CARD=c-1 BRANCH=feat/x
	@[ -n "$(CARD)" ] && [ -n "$(BRANCH)" ] || { echo "usage: make lane-start CARD=c-1 BRANCH=<type>/<scope>-<what-changed>"; exit 2; }
	@bash $(ROOT)/scripts/lane-start.sh "$(CARD)" "$(BRANCH)"

lane-overlap: ## Files (HUNKS=1: line ranges too) two branches both change against origin/develop; no BRANCHES means every open PR and every worktree branch ahead of develop: make lane-overlap [BRANCHES="a b"] [HUNKS=1]
	@python3 $(ROOT)/scripts/lane_tools.py overlap $(if $(HUNKS),--hunks) $(BRANCHES)

lane-save: ## Push each worktree's unpushed commits (no force; skips a merge or rebase in progress), list what is uncommitted and older than an hour: make lane-save [WT="a b"]
	@python3 $(ROOT)/scripts/lane_tools.py save $(WT)

session-waiters: ## A Claude process's child shells that only wait (sleep, until, while with pgrep or kill -0) with their age; KILL=1 ends only those: make session-waiters [PID=<claude pid>] [KILL=1]
	@python3 $(ROOT)/scripts/lane_tools.py waiters $(if $(PID),--pid $(PID)) $(if $(KILL),--kill)

preview-move: ## Move the preview worktree of OFFSET to SHA and restart its agents service and worker (DRY_RUN=1 prints the steps): make preview-move OFFSET=400 SHA=<sha>
	@[ -n "$(OFFSET)" ] && [ -n "$(SHA)" ] || { echo "usage: make preview-move OFFSET=400 SHA=<sha>"; exit 2; }
	@python3 $(ROOT)/scripts/lane_tools.py move "$(OFFSET)" "$(SHA)" $(if $(DRY_RUN),--dry-run)
