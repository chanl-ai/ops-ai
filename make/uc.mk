# Use cases as Gherkin files (packages/usecase-bdd), run on a stack that is already up. Nothing here starts one.

.PHONY: uc uc-then-check

uc: ## Run use cases on a running stack: make uc UC=<uc-224 | @sanity | @knowledge> TARGET=<url | branch | staging | local> LAYER=<api|sdk|ui|all> [OUT=result.json] [REPORT=folder]
	@$(call files_only_refuse,box-uc)
	@if { [ -z "$(TARGET)" ] || [ "$(TARGET)" = local ]; } && [ -n "$(UC)" ] && [ "$(LAYER)" = ui ] && ls docs/usecases/*/scripts/test-$(UC)-ui.mjs >/dev/null 2>&1 && ! grep -rlq "@$(UC)\b" packages/usecase-bdd/features 2>/dev/null; then \
	  echo "uc: $(UC) is an old .mjs use case; running its ui script, video and trace go to test-results/evidence"; \
	  mkdir -p test-results; \
	  OPS_EVIDENCE_DIR="$(CURDIR)/test-results/evidence" node scripts/usecase.mjs test --uc "$(UC)" --layer ui; rc=$$?; \
	  [ -z "$(OUT)" ] || printf '{"uc":"%s","layer":"ui","harness":"mjs","exit":%s}\n' "$(UC)" "$$rc" > "$(OUT)"; \
	  exit $$rc; \
	fi; \
	node packages/usecase-bdd/run.mjs --uc "$(or $(UC),@sanity)" --target "$(or $(TARGET),local)" --layer "$(or $(LAYER),api)" $(if $(OUT),--out "$(OUT)") $(if $(REPORT),--report "$(REPORT)")

uc-then-check: ## Refuse a change to a use case's Then lines unless the pull request body has "Expected behaviour changed: <why>": make uc-then-check [BASE=origin/develop] [BODY=pr-body.md]
	@python3 scripts/check_then_changes.py --base "$(or $(BASE),origin/develop)" $(if $(BODY),--body-file "$(BODY)")
