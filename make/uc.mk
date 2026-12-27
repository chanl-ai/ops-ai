# Use cases as Gherkin files (packages/usecase-bdd), run on a stack that is already up. Nothing here starts one.

.PHONY: uc uc-then-check

uc: ## Run use cases on a running stack: make uc UC=<uc-224 | @sanity | @knowledge> TARGET=<url | branch | staging | local> LAYER=<api|sdk|ui|all> [OUT=result.json] [REPORT=folder]
	@$(call files_only_refuse,box-uc)
	@node packages/usecase-bdd/run.mjs --uc "$(or $(UC),@sanity)" --target "$(or $(TARGET),local)" --layer "$(or $(LAYER),api)" $(if $(OUT),--out "$(OUT)") $(if $(REPORT),--report "$(REPORT)")

uc-then-check: ## Refuse a change to a use case's Then lines unless the pull request body has "Expected behaviour changed: <why>": make uc-then-check [BASE=origin/develop] [BODY=pr-body.md]
	@python3 scripts/check_then_changes.py --base "$(or $(BASE),origin/develop)" $(if $(BODY),--body-file "$(BODY)")
