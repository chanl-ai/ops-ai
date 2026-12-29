.PHONY: docs-verify docs-guides-check

##@ Docs

docs-verify: ## Docs live in mapped docs/ folders; folder READMEs are briefs
	node scripts/check-docs.mjs
	@$(MAKE) -s docs-guides-check
	node scripts/check-public-paths.mjs --self-test
	node scripts/check-public-paths.mjs
	python3 scripts/scrub_board_paths.py
	@# A docs-only change skips CI's checks job, so the image rule runs here too (make checks has it as md-images).
	python3 scripts/check_md_images.py
	python3 scripts/agent_skills.py --check
	python3 scripts/wf_builder_examples.py --check
	@# It reads the examples' YAML, so it runs on the workspace's Python, which has PyYAML; a bare runner's python3 does not.
	uv run --quiet python scripts/check_examples.py --check
	@# The docs app's links, reader page rules, icons and tables run only in `pnpm build`, which Vercel runs for main.
	pnpm -C apps/docs check:links
	pnpm -C apps/docs test

docs-guides-check: ## Every CLAUDE.md, TRAPS.md and AGENTS.md: links, anchors, repo paths and make targets resolve; every agent and folder guide links its standards and cites rule ids that exist
	node scripts/check-doc-routes.mjs --self-test
	node scripts/check-doc-routes.mjs
	node scripts/check-guides.mjs --self-test
	node scripts/check-guides.mjs
	node scripts/check-standards-refs.mjs --self-test
	node scripts/check-standards-refs.mjs
