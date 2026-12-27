# Preview stacks: a branch in review gets its own worktree and its own running stack on its own ports, at most three,
# while :3016 runs the latest develop (or main). scripts/preview.py owns the list and the offsets; the stack is the
# ordinary one.
#   make wt BRANCH=feat/x          worktree under ../ops-ai-worktrees/feat/x, installs, starts its stack
#   make wt-list                   branch, console URL and age; regenerates the local page
#   make wt-stop BRANCH=feat/x     stops it by pid and drops its offset's database volume; the worktree stays
#   make review-develop            moves :3016 to the latest origin/develop and restarts it (data stays); no-op when already there
#   make review-main               the same for origin/main
.PHONY: wt wt-list wt-stop review-main review-develop

##@ Preview stacks

PREVIEW_WORKTREES ?= $(abspath $(STACK_HOME)/../ops-ai-worktrees)
PREVIEW_PAGE ?= $(STACK_HOME)/.run/previews.html
PREVIEW = python3 $(ROOT)/scripts/preview.py --home $(STACK_HOME) --worktrees $(PREVIEW_WORKTREES) --run-root $(STACK_HOME)/.run --page $(PREVIEW_PAGE) --data-root $(STACK_HOME)/.data $(if $(DRY_RUN),--dry-run)

wt: ## Stack for BRANCH on the next free port offset, run from a preview tree of its own under ops-ai-worktrees/BRANCH (reused when it is there; the lane's tree is left alone); refuses a fourth, naming the three
	@$(call files_only_refuse,box-dev)
	@$(PREVIEW) start --branch "$(BRANCH)"

wt-list: ## Each preview's branch, console URL and age; rewrites the previews page (PREVIEW_PAGE, default .run/previews.html)
	@$(PREVIEW) list

wt-stop: ## Stop BRANCH's preview by pid and drop its offset's database volume; the worktree stays
	@$(PREVIEW) stop --branch "$(BRANCH)"

# The one recipe behind review-main and review-develop: $(call REVIEW_FOLLOW,<branch>). When the review worktree is
# already at origin/<branch> after the fetch, nothing restarts, so a caller on a timer does not bounce :3016 for no change.
# Every step after the fetch is chained with &&, the `fi` included: a `;` there lets a failed fetch fall through to the
# checkout and restart, on a stale origin/<branch>, and the recipe still exits 0.
define REVIEW_FOLLOW
@[ -e "$(REVIEW_DIR)/.git" ] || { echo "make review-$(1): no review worktree at $(REVIEW_DIR); make review BRANCH=$(1) makes it"; exit 1; }
@[ -z "$$(git -C "$(REVIEW_DIR)" status --porcelain --untracked-files=no)" ] || { echo "make review-$(1): $(REVIEW_DIR) has uncommitted changes; commit or remove them there"; exit 1; }
@if [ -n "$(DRY_RUN)" ]; then echo "would: git fetch origin $(1); stop with 'already at <sha>' when $(REVIEW_DIR) is at origin/$(1); else checkout --detach origin/$(1) in $(REVIEW_DIR); make install; AUTH=platform OPS_CONSOLE_PORT=3016 make -C $(REVIEW_DIR) restart; print ':3016 now <sha>'"; exit 0; fi; \
  git -C "$(STACK_HOME)" fetch -q origin $(1) && \
  if [ "$$(git -C "$(REVIEW_DIR)" rev-parse HEAD)" = "$$(git -C "$(REVIEW_DIR)" rev-parse origin/$(1))" ]; then \
    echo "make review-$(1): :3016 already at $$(git -C "$(REVIEW_DIR)" rev-parse --short HEAD)"; exit 0; fi && \
  git -C "$(REVIEW_DIR)" checkout -q --detach origin/$(1) && \
  $(MAKE) -s -C "$(REVIEW_DIR)" install && \
  AUTH=platform OPS_CONSOLE_PORT=3016 $(MAKE) -C "$(REVIEW_DIR)" restart && \
  echo ":3016 now $$(git -C "$(REVIEW_DIR)" rev-parse --short HEAD)"
endef

review-develop: ## Move the :3016 stack to the latest origin/develop and restart it, never reset; does nothing when already there (DRY_RUN=1 prints the steps)
	$(call REVIEW_FOLLOW,develop)

review-main: ## Move the :3016 stack to the latest origin/main and restart it, never reset; does nothing when already there (DRY_RUN=1 prints the steps)
	$(call REVIEW_FOLLOW,main)
