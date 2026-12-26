# Staging on one Fly app from one image (docs/deploy/fly-staging.md): build, deploy, migrate, grants, health, click walk, smoke check.
# App names come from ~/.config/ops-ai/staging.env (deploy/fly/staging.env.example); each recipe loads it with stg_env.sh
# and stops with a message when it is missing.
.PHONY: env-pull stg-deploy stg-deploy-ci stg-health stg-model-keys model-key-create model-key-revoke model-gateway-probe stg-rollback stg-smoke stg-db-reset stg-db-restore stg-db-snapshot stg-prototype-up stg-prototype-down

##@ Staging

stg-deploy: ## Build and deploy REF (default HEAD) to your staging app (STG_APP), apply grants, check every process, walk the console
	sh $(ROOT)/deploy/fly/stg_deploy.sh

stg-deploy-ci: ## Deploy REF (default develop) to staging on GitHub (deploy-staging.yml) and watch the run; SKIP_WALK=1, REASON=; changes the live app
	sh $(ROOT)/deploy/fly/stg_deploy_ci.sh

stg-prototype-up: ## Try a risky change on a throwaway Fly app <prefix>-proto-<NAME> that shares staging's database: make stg-prototype-up NAME=<short> SECRETS_PROJECT=<project> OPENAI_API_KEY=<in env> [PROTO_KEEP=1] [DRY=1]; refuses a branch with a migration; ends the app on exit unless PROTO_KEEP=1; expires in 2 hours
	sh $(ROOT)/deploy/fly/stg_prototype.sh up

stg-prototype-down: ## Destroy a throwaway app: make stg-prototype-down NAME=<short>, or EXPIRED=1 for every one past its expiry; an app already gone is fine; DRY=1 prints the steps
	sh $(ROOT)/deploy/fly/stg_prototype.sh down

stg-rollback: ## Swap the machine back to the image of the release before the current one (or TO=<sha>) and check every process: no build, grants or walk; refused unless staging's database records every migration chain at that image's newest revision; DRY=1 prints that and stops
	@. $(ROOT)/deploy/fly/stg_env.sh; ref="$(TO)"; [ -n "$$ref" ] || ref=$$(fly releases -a "$$STG_APP" --json | python3 -c \
	  "import json,sys; r=[x for x in json.load(sys.stdin) if x['Status']=='complete']; print(r[1]['ImageRef'].rsplit(':',1)[1] if len(r)>1 else '')"); \
	[ -n "$$ref" ] || { echo "stg-rollback: no earlier release"; exit 1; }; \
	echo "stg-rollback: to $$ref (migrations stay applied; the database is asked first whether $$ref may start)"; \
	REF=$$ref STG_ROLLBACK=1 sh $(ROOT)/deploy/fly/stg_deploy.sh

stg-db-reset: ## Empty staging's database and rebuild it at origin/develop (snapshot first, last 3 kept; migrate, grants, first admin, roles teams, walk); CONFIRM=staging; for after a PR head with new migrations; changes the live app
	sh $(ROOT)/deploy/fly/stg_db_reset.sh

stg-db-snapshot: ## Copy staging's database to a file (last 3 kept); stg-db-reset and a PR-head stg-deploy do it on their own
	sh $(ROOT)/deploy/fly/stg_db_snapshot.sh

stg-db-restore: ## Put staging's database back to a snapshot: make stg-db-restore SNAP=<id> CONFIRM=staging (ids are listed when SNAP is missing)
	sh $(ROOT)/deploy/fly/stg_db_restore.sh

stg-smoke: ## Run the deploy's smoke check (deploy/fly/smoke.mjs) against staging without deploying, as the roles team's admin in STG_ROLES_TEAM; writes to staging, so only the owner runs it
	sh $(ROOT)/deploy/fly/stg_smoke.sh

stg-model-keys: ## Issue model keys models-service knows (after its database was rebuilt), set the OPS_MODELS_KEY_* Fly secrets, restart and check them; BUDGET= (default 25); changes the live app
	sh $(ROOT)/deploy/fly/stg_model_keys.sh

model-key-create: ## Make a capped, expiring model key for a client of staging's model gateway (ENV=staging NAME= CAP=<usd, default 5> RATE=<per minute, default 60> EXPIRES_DAYS=<default 7>); saved only to ~/.config/ops-ai/model-key-staging, never shown; REPLACE=1 overwrites that file
	@sh $(ROOT)/deploy/fly/stg_model_keys.sh gateway

model-key-revoke: ## End a gateway model key's secret at once (ENV=staging NAME=); its name stays used, so make a new key under another name
	@sh $(ROOT)/deploy/fly/stg_model_keys.sh revoke

model-gateway-probe: ## No-spend check that staging's model gateway is on and refuses a call with no key or a wrong key (401); run it after a staging deploy (ENV=staging)
	@[ "$(or $(ENV),staging)" = staging ] || { echo "model-gateway-probe: ENV must be staging"; exit 2; }
	@. $(ROOT)/deploy/fly/stg_env.sh; python3 $(ROOT)/deploy/fly/probe_model_gateway.py "https://$$STG_APP.fly.dev"

stg-health: ## Every process on the staging machine, up or down, and that the live converter runs as its own user with no machine secrets and no way into /data (read only)
	@. $(ROOT)/deploy/fly/stg_env.sh; fly ssh console -a "$$STG_APP" -C "python3 /app/deploy/host/ops_host.py --check /app/deploy/fly/processes.toml"
	@. $(ROOT)/deploy/fly/stg_env.sh; fly ssh console -a "$$STG_APP" -C "python3 /app/deploy/fly/check_converter_lockdown.py"

env-pull: ## Optional: write the config files your secrets manager holds under FILE_<NAME> (CONFIG=stg or dev; set OPS_SECRETS_CMD to the command that prints them as JSON) into $OPS_STAGING_CONFIG (default ~/.config/ops-ai), mode 600; make env-pull SECRETS_PROJECT=<project> [CONFIG=stg|dev]; never prints a value
	@python3 $(ROOT)/scripts/env_pull.py --project "$(SECRETS_PROJECT)" --config "$(or $(CONFIG),stg)"
