# The local stack: compose (PostgreSQL, OPA), migrations, then the agents service, tools service and console in the
# background. scripts/stack.sh is the process manager: logs in .logs/<svc>.log, pids in .run/<svc>.pid.
.PHONY: stack-guard db-owner-guard offset-guard paid-key-guard port-list converter-up converter-down up sample-install down restart reset-db health logs ports demo-model docs-accuracy docs-baseline sample-team sample-library sample-teams demo-walk court-order-demo demo demo-salesforce demo-salesforce-templates demo-salesforce-walk fake-apps

##@ Stack (one per machine)

# A stack calls a paid model only when one is named (DEMO_MODEL=<name>, on the command or in .env). A key is not asking:
# with no name every alias `make up` points stays on the fake model. One set by hand (make demo-model ALIAS=builder)
# keeps its model, and `make up` names it when its connection moves under it. Aliases following OPENAI_API_TYPE /
# OPENAI_API_BASE call that server, and are named as maybe paid.
DEMO_MODEL ?= fake
# The guardrail checks and memory extraction: a non-reasoning model, so a check takes about a second rather than five
# and a reply's end does not wait on a slow extraction.
# The chat alias the agents name stays on a reasoning model, gpt-5.4-nano: gpt-4.1-mini answered without calling
# load_skill, so an agent's skill was never read (seed-walk check a). DEMO_MODEL stays on `default`, which reads
# documents. Under DEMO_MODEL=fake the other two are fake as well: a start that names no model is not paid.
# A blank left by an env file's comment or an empty value is no name, and an env file's quotes are not part of one.
DEMO_FAST_DEFAULT := gpt-4.1-mini
DEMO_CHAT_DEFAULT := gpt-5.4-nano
model-name = $(strip $(subst ",,$(subst ',,$(1))))
override DEMO_MODEL := $(or $(call model-name,$(DEMO_MODEL)),fake)
ifeq ($(DEMO_MODEL),fake)
override DEMO_FAST_MODEL := fake
override DEMO_CHAT_MODEL := fake
else
override DEMO_FAST_MODEL := $(or $(call model-name,$(DEMO_FAST_MODEL)),$(DEMO_FAST_DEFAULT))
override DEMO_CHAT_MODEL := $(or $(call model-name,$(DEMO_CHAT_MODEL)),$(DEMO_CHAT_DEFAULT))
endif
# The aliases `make up` points at the same place: all of them at the fake, or those it puts on a named model.
RUN_ALIASES = $(if $(filter fake,$(DEMO_MODEL)),default guardrail-check gpt-5.5 memory-extract extract bank-standard,default extract$(if $(filter-out fake,$(DEMO_FAST_MODEL)), guardrail-check memory-extract)$(if $(filter-out fake,$(DEMO_CHAT_MODEL)), gpt-5.5))
# Warns of every alias and connection that calls somewhere other than this machine; `make health` and `make up` run it.
MODEL_CHECK = uv run --quiet --project $(ROOT) python $(ROOT)/scripts/model_check.py --warn
# Said at the end of `make up`, from what the aliases are by then: every one whose calls may be paid, apart from those
# the paid line has named.
# Before the paid line has been printed, the report leaves no alias out.
MODEL_REPORT_ALL = uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_model.py --report
MODEL_REPORT = $(MODEL_REPORT_ALL)$(if $(filter-out fake,$(DEMO_MODEL)), default guardrail-check gpt-5.5 memory-extract extract)

# The converter worker (deploy/fly/Dockerfile target converter): one container per stack, named by the offset, image
# built once. It sits on an internal network with no route out; a relay from the same image, on that network and the
# default one, publishes 127.0.0.1:8780 + offset (8770 is the runner's). make up CONVERTER=1 points documents at it.
CONVERTER_IMAGE ?= ops-ai/converter:dev
CONVERTER_NAME := ops-converter-$(OPS_PORT_OFFSET)
CONVERTER_NET := ops-converter-net-$(OPS_PORT_OFFSET)
CONVERTER_LOCKDOWN := --read-only --cap-drop ALL --security-opt no-new-privileges --user 10001:10001 --pids-limit 256

# The image carries the hash of the server it was built from, so a changed server.py is built again and not kept.
CONVERTER_SRC := $(shell git -C $(ROOT) hash-object deploy/images/converter/server.py 2>/dev/null)

converter-up: ## Build the converter image when its server changed and run it with no network out, reached on 127.0.0.1:OPS_CONVERTER_PORT (8780 + offset) through a relay; make up CONVERTER=1 then gives documents-service pages for Word files and decks
	@[ "$$(docker image inspect -f '{{index .Config.Labels "ops.converter.src"}}' $(CONVERTER_IMAGE) 2>/dev/null)" = "$(CONVERTER_SRC)" ] || python3 $(ROOT)/scripts/at-most.py 1 heavy -- docker build --target converter --label ops.converter.src=$(CONVERTER_SRC) -t $(CONVERTER_IMAGE) -f $(ROOT)/deploy/fly/Dockerfile $(ROOT)
	@docker stop $(CONVERTER_NAME) $(CONVERTER_NAME)-relay >/dev/null 2>&1 || true
	@docker network inspect $(CONVERTER_NET) >/dev/null 2>&1 || docker network create --internal $(CONVERTER_NET) >/dev/null
	@docker run -d --rm --name $(CONVERTER_NAME) --network $(CONVERTER_NET) $(CONVERTER_LOCKDOWN) --memory 1g \
		--tmpfs /tmp:size=512m,mode=1777 --tmpfs /home/ops:size=256m,uid=10001,gid=10001 $(CONVERTER_IMAGE) >/dev/null
	@docker run -d --rm --name $(CONVERTER_NAME)-relay $(CONVERTER_LOCKDOWN) --memory 64m \
		-p 127.0.0.1:$(OPS_CONVERTER_PORT):8770 $(CONVERTER_IMAGE) python /app/relay.py 8770 $(CONVERTER_NAME) 8770 >/dev/null
	@docker network connect $(CONVERTER_NET) $(CONVERTER_NAME)-relay
	@for i in $$(seq 1 30); do curl -sf -m 1 http://127.0.0.1:$(OPS_CONVERTER_PORT)/health >/dev/null && echo "converter up: http://127.0.0.1:$(OPS_CONVERTER_PORT)" && exit 0; sleep 1; done; echo "converter did not answer: docker logs $(CONVERTER_NAME)"; exit 1

converter-down: ## Stop the converter container of this stack, its relay and its network
	@docker stop $(CONVERTER_NAME) $(CONVERTER_NAME)-relay >/dev/null 2>&1 || true
	@docker network rm $(CONVERTER_NET) >/dev/null 2>&1 || true
	@echo "converter down"

# MONO=1 runs seven Python services and the worker as one process (services/mono), each on its own port with its
# own settings, in less memory: for a small install or a development machine. The runner executes team-written code
# and stays a process of its own. Only `make up` reads MONO: every other target works on the stack as it was started
# (scripts/stack.sh, started_mode), and `make up` without it keeps that mode; MONO=0 goes back to a process each.
# One answer for the whole run, the makes it calls included, asked before anything stops: the pid files go with a stop.
ifeq ($(origin OPS_STACK_MONO),undefined)
  export OPS_STACK_MONO := $(shell MONO='$(filter 1,$(MONO))' OPS_RUN_DIR='$(OPS_RUN_DIR)' OPS_LOG_DIR='$(OPS_LOG_DIR)' $(foreach p,MODELS PLATFORM AGENTS TOOLS FILES DOCUMENTS KB,OPS_$(p)_PORT='$(OPS_$(p)_PORT)') $(STACK) mode 2>/dev/null)
endif
up: export OPS_STACK_MONO := $(if $(strip $(MONO)),$(if $(filter 1,$(MONO)),1,0),$(OPS_STACK_MONO))

up: stack-guard db-owner-guard offset-guard paid-key-guard db-up ## Compose, migrate every chain in place, then the services, the worker, models-service and the demo fakes; MONO=1 runs the Python services and the worker as one process; AUTH=platform signs in through platform-service; RESET=1 wipes the database first (as make reset-db); a new database gets the sample team (SAMPLE=0 skips); OPS_INFRA=external uses side containers and skips db-up/db-down; OPS_INFRA=shared (offset stacks) reuses the default stack's containers with its own database
	@# A mistyped database name stops here, with a running stack left as it is. A shared stack makes its own below.
	@if [ "$(OPS_INFRA)" != shared ] && [ "$(RESET)" != 1 ]; then uv run --quiet --project $(ROOT) python $(ROOT)/scripts/schema_sync.py "$(OPS_DATABASE_URL)" --exists || exit 1; fi
	@# Services started before their code last changed run old code: stopped here, started again after the schema step.
	@$(STACK) stop-stale || { $(MODEL_REPORT_ALL); exit 1; }
	@# Always migrate, never drop data on its own. A chain the database holds ahead of this checkout, or one that never
	@# ran a revision its chain now puts before its head, stops here with the chain named; only RESET=1 or make reset-db
	@# wipes. KEEP_DATA=1 is accepted and changes nothing.
	@if [ "$(OPS_INFRA)" = shared ]; then uv run --quiet --project $(ROOT) python $(ROOT)/scripts/schema_sync.py "$(OPS_DATABASE_URL)" --create --run-dir "$(OPS_RUN_DIR)" --checkout "$(ROOT)" $(if $(filter 1,$(ADOPT_DB)),--adopt) || exit 1; fi
	@if [ "$(RESET)" = "1" ]; then $(MAKE) -s reset-db; fi
	@uv run --quiet --project $(ROOT) python $(ROOT)/scripts/schema_sync.py "$(OPS_DATABASE_URL)" || { \
		echo "make up stopped: the database does not match this checkout (above). Nothing was changed."; $(MODEL_REPORT_ALL); exit 1; }
	@$(MAKE) -s migrate || { echo "make up stopped: a migration failed, or the database skipped a revision its chain now puts before its head (above; the lines name which). The database keeps what applied; fix the migration, or run make reset-db."; $(MODEL_REPORT_ALL); exit 1; }
	@# The first admin, through platform-service's bootstrap: its password is kept in .run/dev-admin.env for make sample-team.
	@uv run --quiet --project $(ROOT) python $(ROOT)/scripts/dev_admin.py || { $(MODEL_REPORT_ALL); exit 1; }
	@# A migration that just landed makes every process started before it stale: stopped here, started below.
	@$(STACK) stop-stale || { $(MODEL_REPORT_ALL); exit 1; }
	@$(STACK) up --no-worker || { $(MODEL_REPORT_ALL); exit 1; }
	@$(MAKE) -s plugins-check || { $(MODEL_REPORT_ALL); exit 1; }
	@# The dev mail and bank fakes answer at this machine's private address, which moves with the network; the
	@# egress list is brought up to date with it so mail and bank calls are not refused after a move.
	@uv run --quiet --project $(ROOT) python $(ROOT)/scripts/dev_egress.py || { $(MODEL_REPORT_ALL); exit 1; }
	@# Each seeded mailbox's password secret, for its team: without it tools-service refuses every read of the mailbox.
	@uv run --quiet --project $(ROOT) python $(ROOT)/scripts/dev_mailbox_secrets.py || { $(MODEL_REPORT_ALL); exit 1; }
	@# The stack's aliases run on the fake model, or on the one DEMO_MODEL names. Use cases and tests start their own
	@# services and keep the fake. An alias an admin pointed at their own model in the console is left there
	@# (KEEP_ADMIN_CHOICE). Naming no model points bank-standard at the fake too; naming one leaves
	@# every alias on the fake that is not in RUN_ALIASES, bank-standard among them, there.
	@# This run's key is saved once, before the first alias; the alias steps only point the connection at its name.
	@{ uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_model.py --key '$(DEMO_MODEL)' && \
		export KEEP_ADMIN_CHOICE=1 REPORT_AT_END=1 KEY_IS_SET=1 RUN_ALIASES="$(RUN_ALIASES)" && \
		MODEL='$(DEMO_MODEL)' uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_model.py && \
		ALIAS=guardrail-check MODEL='$(DEMO_FAST_MODEL)' uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_model.py && \
		ALIAS=gpt-5.5 MODEL='$(DEMO_CHAT_MODEL)' uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_model.py && \
		ALIAS=memory-extract MODEL='$(DEMO_FAST_MODEL)' uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_model.py && \
		ALIAS=extract MODEL='$(DEMO_MODEL)' uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_model.py$(if $(filter fake,$(DEMO_MODEL)), && \
		ALIAS=bank-standard MODEL=fake uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_model.py); } || { $(MODEL_REPORT_ALL); $(MODEL_CHECK); exit 1; }
	@# The worker keeps a mailbox tools-service refused (no secret, or a mail host not yet on the egress list) aside until
	@# the record changes, so it starts only after both seeds, and after the aliases are where this run wants them.
	@$(STACK) start worker || { $(MODEL_REPORT_ALL); $(MODEL_CHECK); exit 1; }
	$(if $(filter-out fake,$(DEMO_MODEL)),@uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_model.py --paid default guardrail-check gpt-5.5 memory-extract extract || { $(MODEL_REPORT_ALL); $(MODEL_CHECK); exit 1; })
	@$(STACK) health || { $(MODEL_REPORT); $(MODEL_CHECK); exit 1; }
	@# Every member role has an account that signs in, so a walk or a use case as any role never needs a manual seed.
	@# A warning, not a stop: a stack started with its own seed file or everyone as admin holds other roles by design.
	@$(MAKE) -s seed-roles ENV=local || echo "make up: a member role cannot sign in with its seeded account (lines above); walks as that role will fail"
	@$(MAKE) -s sample-install || { $(MODEL_REPORT); $(MODEL_CHECK); exit 1; }
	@$(MODEL_REPORT)
	@$(MODEL_CHECK)

# Before the stack is touched: a named model with no key would start everything and fail at the first answer.
paid-key-guard:
	$(if $(filter-out fake,$(DEMO_MODEL)),@uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_model.py --need-key '$(DEMO_MODEL)' '$(DEMO_FAST_MODEL)' '$(DEMO_CHAT_MODEL)')

# A new database gets the sample team once, so a fresh clone has people, knowledge and agents to try, and the demo
# policy library in team Platform where the signed-in dev admin sees it; the markers go with the database (make reset-db
# removes them). Each touch has a line of its own with no $(MAKE): make -n runs a line holding $(MAKE), skips this one.
# The markers of a database other than the stack's own carry its name, so pointing the stack at a second database
# installs the sample there too.
SAMPLE_DB = $(lastword $(subst /, ,$(firstword $(subst ?, ,$(OPS_DATABASE_URL)))))
SAMPLE_MARK = $(if $(filter $(DB_NAME),$(SAMPLE_DB)),,.$(SAMPLE_DB))
SAMPLE_TEAM = $(OPS_RUN_DIR)/sample-team.installed$(SAMPLE_MARK)
SAMPLE_LIBRARY = $(OPS_RUN_DIR)/sample-library.installed$(SAMPLE_MARK)

sample-install: ## The sample team and the demo policy library, once per database (make up runs it; SAMPLE=0 skips)
	@if [ "$(SAMPLE)" != "0" ] && [ ! -f "$(SAMPLE_TEAM)" ]; then $(MAKE) -s sample-team; fi
	@if [ "$(SAMPLE)" != "0" ]; then touch "$(SAMPLE_TEAM)"; fi
	@if [ "$(SAMPLE)" != "0" ] && [ ! -f "$(SAMPLE_LIBRARY)" ]; then $(MAKE) -s sample-library; fi
	@if [ "$(SAMPLE)" != "0" ]; then touch "$(SAMPLE_LIBRARY)"; fi

reset-db: ## Wipe the stack's database and rebuild it empty from the chains; asks first (CONFIRM=yes skips)
	@if [ "$(CONFIRM)" != yes ]; then \
		printf 'Wipe %s, which every checkout of this machine shares? Type yes: ' "$(OPS_DATABASE_URL)"; read answer; \
		[ "$$answer" = yes ] || { echo "reset-db: nothing changed"; exit 1; }; \
	fi
	@$(STACK) stop-for-reset
	@rm -f "$(SAMPLE_TEAM)" "$(SAMPLE_LIBRARY)"
	@uv run --quiet --project $(ROOT) python $(ROOT)/scripts/schema_sync.py "$(OPS_DATABASE_URL)" --reset --confirmed-by-reset-db
	@$(MAKE) -s migrate

down: ## Stop what `make up` started, then compose (KEEP_DB=1 leaves compose running)
	@$(STACK) down
	@if [ "$(KEEP_DB)" != "1" ]; then $(MAKE) -s db-down; fi

# What ran is kept with the database around every migrate (scripts/schema_sync.py): --begin before it notes each
# chain's head, --note after it records the revisions that ran between that head and the one left. make migrate and
# make restart are the callers, so the record never trails the version tables.
BEGIN_REVISIONS = uv run --quiet --project $(ROOT) python $(ROOT)/scripts/schema_sync.py "$(OPS_DATABASE_URL)" --begin
NOTE_REVISIONS = uv run --quiet --project $(ROOT) python $(ROOT)/scripts/schema_sync.py "$(OPS_DATABASE_URL)" --note
# $(call MIGRATE_NOTING,<make flags>,<service folders in order>): migrate each, stopping at the first that fails, then
# note what ran whether or not one failed: the chains before a failure did migrate, and a later run cannot tell what
# they ran. The stale-process note is only for a migrate that worked. Fails when any step did.
MIGRATE_NOTING = failed=0; for d in $(2); do $(MAKE) $(1) -C $$d migrate || { failed=1; break; }; done; [ $$failed != 0 ] || $(STACK) note-migrations || failed=1; $(NOTE_REVISIONS) || failed=1; [ $$failed = 0 ]

restart: ## Restart the services `make up` started (SVC=agents|worker|tools|kb|files|platform|console for one; under MONO=1 a Python service restarts the one process), migrating each first
	@# Each service's chain is applied between stop and start, as make up does, so a restart of newer code never
	@# meets a table without its new columns. The chains are the ones the start would run (migration-dirs: seven under
	@# MONO=1, none for the console, the runner and the fakes), so each is noted here and none runs unrecorded.
	@$(call files_only_refuse,box-dev)
	@if [ -n "$(SVC)" ]; then \
		$(STACK) restart-scope $(SVC) && $(STACK) stop $(SVC) && \
		dirs=$$($(STACK) migration-dirs $(SVC)) && \
		{ [ -z "$$dirs" ] || { $(BEGIN_REVISIONS) && { $(call MIGRATE_NOTING,-s,$$dirs); }; }; } && \
		$(STACK) start $(SVC); \
	else \
		$(STACK) down && $(BEGIN_REVISIONS) && \
		{ $(call MIGRATE_NOTING,-s,$(SVC_DIR_agents) $(SVC_DIR_tools) $(SVC_DIR_models) $(SVC_DIR_kb) $(SVC_DIR_platform) $(SVC_DIR_files) $(SVC_DIR_documents)); } && \
		$(STACK) up; \
	fi
	@$(MAKE) -s plugins-check
	@$(STACK) health $(SVC)

health: ## Probe every service, OPA and PostgreSQL; shows port, state and who owns the listener; warns of models called off this machine
	@$(STACK) health; rc=$$?; $(MODEL_CHECK); exit $$rc

sample-team: ## Install the sample team (scripts/sample-team/sample-team.json) as the first admin; a second run finds it (NAME= another team, EXPECT_FOUND=1 fails on anything made)
	@MODEL='$(DEMO_MODEL)' uv run --quiet --project $(ROOT) python $(ROOT)/scripts/sample_team.py install $(if $(NAME),--name "$(NAME)") $(if $(EXPECT_FOUND),--expect-found)

sample-library: ## Install the demo policy library (scripts/sample-team/library/library.json) in team Platform as the platform dev role; a second run finds it (EXPECT_FOUND=1 fails on anything made)
	@uv run --quiet --project $(ROOT) python $(ROOT)/scripts/sample_library.py $(if $(EXPECT_FOUND),--expect-found)

sample-teams: ## Install the first teams (scripts/sample-team/teams/*.json) with their people and knowledge, and each team's assistant; a second run finds them
	@for f in $(ROOT)/scripts/sample-team/teams/*.json; do \
		uv run --quiet --project $(ROOT) python $(ROOT)/scripts/sample_team.py install --manifest "$$f" $(if $(EXPECT_FOUND),--expect-found) || exit 1; \
	done

logs: ## Follow one service's log: make logs SVC=agents|tools|runner|console (FOLLOW=0 to print and exit); under MONO=1 a Python service's lines are picked out of the one log, SVC=mono shows them all
	@OPS_LOGS_FOLLOW=$(if $(FOLLOW),$(FOLLOW),1) $(STACK) logs $(SVC)

runner-wasm: ## Fetch the code runner's pinned Python build into .data/runner and check its SHA-256 (make up does it too)
	@$(MAKE) -s -C services/runner-service wasm

demo-walk: ## Walk the sample team: chat, guardrail, bank reads, a write a person approves, then an emailed levy notice to the second reply (PASS/FAIL each; re-runnable)
	@uv run --quiet --project $(ROOT) python $(ROOT)/scripts/sample_walk.py $(if $(NAME),--name "$(NAME)")

court-order-demo: ## The court order demo: set up what is missing (FOUND, MADE or FIXED per line), then a notice walked to its end, PASS or FAIL per step, with the links to open; restarts nothing. MODE=upload (default) or mail (the notice emailed, the answer read in its sender's inbox); ENV=staging; SETUP_ONLY=1 stops after the setup; LONG=1 the six-page notice; DECIDE=console a person decides each Human Task; TEAM= another team name
	@uv run --quiet --project $(ROOT) python $(ROOT)/deploy/fly/staging/mailbox_demo.py $(if $(filter 1,$(SETUP_ONLY)),setup,run --mode $(or $(MODE),upload) $(if $(filter 1,$(LONG)),--long) $(if $(filter console,$(DECIDE)),--decide-in-console)) --env $(or $(ENV),local) $(if $(TEAM),--team-name "$(TEAM)")

demo: sample-team demo-walk ## Install the sample team, then walk it

demo-risk: ## The AI Risk demo on a fresh or running stack: Risk and saved projects on, answers on a real model (needs OPENAI_API_KEY), then as Priya the business lines, the Team corpus and three projects; safe to run again. ENV=staging: the same seed on staging as its roles admin, a dry run until CONFIRM=<that email>
ifeq ($(ENV),staging)
	@DEMO_ENV=staging CONFIRM=$(CONFIRM) uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_risk.py
else
	@[ -n "$(OPENAI_API_KEY)" ] || { echo "make demo-risk: no OPENAI_API_KEY (environment or the main checkout's .env); the demo's answers need a real model, so nothing was started" >&2; exit 2; }
	@$(MAKE) -s up OPS_FLAGS=$(if $(filter risk_area,$(subst $(comma), ,$(OPS_FLAGS))),$(OPS_FLAGS),$(if $(OPS_FLAGS),$(OPS_FLAGS)$(comma))risk_area) OPS_RISK_SOURCE=stored
	@$(MAKE) -s demo-model ALIAS=bank-standard MODEL=gpt-5.4-mini
	@uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_risk.py
endif

demo-risk-walk: ## After demo-risk: walk the bank story (project, owner, assessment, hand-set level, inventory, audit export, evidence file) and print PASS/FAIL per step; files in .logs/demo-risk-walk. ENV=staging behind the same CONFIRM gate
	@$(if $(filter staging,$(ENV)),DEMO_ENV=staging CONFIRM=$(CONFIRM)) uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_risk_walk.py

fake-apps: ## The fake SharePoint, Confluence and Zendesk that start with the stack: with no DO, allows their addresses as Security, signs SharePoint and Zendesk in for the team (AS=admin) and prints Confluence's made-up address, email and token; APP=confluence|sharepoint|zendesk DO=edit|delete|restrict|sign-out|slow-down|fail|reset [PAGE=<title>] changes an app
	@cd $(ROOT)/services/tools-service/scripts && uv run --quiet --project $(ROOT) python -m fake_apps.setup \
		$(if $(APP),--app '$(APP)') $(if $(DO),--do '$(DO)') $(if $(PAGE),--page '$(PAGE)') $(if $(AS),--admin '$(AS)') $(if $(SECURITY),--security '$(SECURITY)')

demo-salesforce: ## The Salesforce plugin demo on the stack: plugin installed, fake Salesforce (SF=real: the owner's org), model alias, account switch; RESET=1 starts the team admin's steps again
	@SF=$(SF) RESET=$(RESET) PLUGIN_REF=$(PLUGIN_REF) uv run --quiet --project $(ROOT) python $(ROOT)/scripts/demo_salesforce.py

demo-salesforce-templates: ## Story 3 of the Salesforce demo: the team admin adds the plugin's case helper and triage workflow as team copies through the Python SDK, and publishes them
	@# The SDK is its own project (sdk/python), as a developer installs it.
	@uv run --quiet --project $(ROOT)/sdk/python python $(ROOT)/scripts/demo_salesforce.py templates

demo-salesforce-walk: ## Walk the Salesforce demo's five stories in a browser on the stack's console; screenshots in .logs/demo-salesforce (SF=real stops at the owner's Allow)
	@SF=$(SF) node $(ROOT)/scripts/demo-salesforce/walk.mjs

demo-model: ## Point the agents' chat alias at a cheap real OpenAI model (MODEL=gpt-5.4-nano), or back at the fake (MODEL=fake); VIA=staging uses staging's model gateway with the key make model-key-create saved; the drafter needs ALIAS=builder MODEL=gpt-5.4-mini or stronger
	@MODEL=$(MODEL) VIA=$(VIA) uv run python scripts/demo_model.py

docs-accuracy: ## Measure extraction on a generated 200-page faxed loan packet through the stack's API, per document type and field (AS=admin, SMALL=1 one page per document, ALLOW_FAKE=1 runs on the scripted model); JSON in .logs/docs-accuracy
	@uv run --quiet python services/documents-service/scripts/measure_loan_packet.py --as $(AS) \
		$(if $(SMALL),--small) $(if $(ALLOW_FAKE),--allow-fake) $(if $(OUT),--out $(OUT))

docs-baseline: ## Measure extraction on the 20-document short set and 4 look-alike pages, per kind and field; refuses without BUDGET (USD, at most 10); SCRIPTED=1 scores a scripted model with no network; MODEL_AS=platform reads a shared-connection model as the install's Owner; SET=<dir> measures a generated set (set.json and truth files) instead; RECORD=<file> keeps its replies, REPLAY=<file> scores them again with no model or key
	@uv run --quiet python services/documents-service/scripts/measure_extraction_set.py --as $(AS) \
		$(if $(SCRIPTED),--scripted,$(if $(BUDGET),--budget-usd $(BUDGET))) $(if $(ALLOW_FAKE),--allow-fake) $(if $(OUT),--out $(OUT)) \
		$(if $(MODEL_AS),--model-as $(MODEL_AS)) $(if $(SET),--set $(SET)) $(if $(RECORD),--record $(RECORD)) $(if $(REPLAY),--replay $(REPLAY))

docs-load: ## Load the documents job queue and report whether each page was read once: FILES picture PDFs (default 20; FILES=300 for the release run) of PAGES pages; DOCUMENTS=url,url asks two processes in turn; FAKE=<url> points extract at the slow fake first (a host with no path gets /v1; SETUP_AS=platform is the account that sets it up, as the install's Owner); KILL=<pid> KILL_OWNER=<worker> stops one process mid-reading and prints the page its reading resumed from; PG=<dsn> reads the counts, and the run fails when it cannot
	@uv run --quiet python services/documents-service/scripts/measure_job_load.py --as $(or $(AS),admin) \
		--files $(or $(FILES),20) --pages $(or $(PAGES),3) $(if $(DOCUMENTS),--documents $(DOCUMENTS)) \
		$(if $(FAKE),--fake $(FAKE)) $(if $(SETUP_AS),--setup-as $(SETUP_AS)) \
		$(if $(KILL),--kill $(KILL) --kill-owner $(KILL_OWNER)) $(if $(PG),--pg $(PG))

docs-load-fake: ## The slow fake model docs-load points extract at (DELAY seconds per call, default 2; FAKE_PORT default 8747); runs until stopped
	@SLOWFAKE_DELAY=$(or $(DELAY),2) SLOWFAKE_PORT=$(or $(FAKE_PORT),8747) uv run --quiet python services/documents-service/scripts/slow_fake_model.py

ports: ## Print the ports this stack uses
	@printf '  offset %s, compose project %s, state in %s\n' "$(OPS_PORT_OFFSET)" "$(OPS_COMPOSE_PROJECT)" "$(OPS_RUN_DIR)"
	@printf '  console %s (runtime %s), agents %s, tools %s, opa %s, postgres %s\n' $(OPS_CONSOLE_PORT) \
		$(OPS_CONSOLE_RUNTIME_PORT) $(OPS_AGENTS_PORT) $(OPS_TOOLS_PORT) $(OPS_OPA_PORT) $(OPS_PG_PORT)

port-list: ## Print NAME=port for every port this stack binds at OPS_PORT_OFFSET (what the preview picker and the offset guard read)
	@$(foreach v,$(sort $(filter OPS_%_PORT,$(.VARIABLES))),printf '%s=%s\n' $(v) '$($(v))';)

# A files-only lane tree (make lane FILES_ONLY=1) has nothing installed and runs nothing: its stack, previews and use
# cases are its lane box's. $(call files_only_refuse,<box command>) is the first line of each recipe that would start one.
files_only_refuse = d=$$(git -C "$(ROOT)" rev-parse --absolute-git-dir 2>/dev/null) || d=; \
	if [ -n "$$d" ] && [ -e "$$d/lane-files-only" ]; then echo "make: this is a files-only lane tree and nothing is installed in it; use make $(1) NAME=<the lane's box> (docs/architecture/cloud-boxes.md)" >&2; exit 2; fi

stack-guard:
	@$(call files_only_refuse,box-dev)
	@python3 $(ROOT)/scripts/stack_guard.py check --tree $(ROOT) --run-dir $(OPS_RUN_DIR)

# Ahead of offset-guard (which claims .data/offset-N for this branch) and of up's stop-stale (which stops services run
# from another checkout): a refused start leaves both as they were.
db-owner-guard:
	@[ "$(OPS_INFRA)" != shared ] || uv run --quiet --project $(ROOT) python $(ROOT)/scripts/schema_sync.py "$(OPS_DATABASE_URL)" --check-owner --run-dir "$(OPS_RUN_DIR)" --checkout "$(ROOT)" $(if $(filter 1,$(ADOPT_DB)),--adopt)

offset-guard:
	@[ "$(OPS_PORT_OFFSET)" = 0 ] || python3 $(ROOT)/scripts/preview.py check-offset --offset $(OPS_PORT_OFFSET) --root $(ROOT) --run-root $(STACK_HOME)/.run --data-root $(STACK_HOME)/.data

##@ Call an API as a dev user

# `make api GET /v1/me AS=viewer`: the method and path are the words after `api`, so they become goals that do nothing.
# A query string goes in Q=, since make reads any word holding `=` as a variable.
ifneq ($(filter api,$(firstword $(MAKECMDGOALS))),)
API_WORDS := $(wordlist 2,$(words $(MAKECMDGOALS)),$(MAKECMDGOALS))
# A path's colons (plugin:opsai.salesforce) are escaped, or make reads the path as a rule's target and prerequisites.
$(eval $(subst :,\:,$(API_WORDS)):;@:)
endif
# make's built-in AS (the assembler, `as`) means `AS ?=` never applies; only an unset or built-in AS takes the default.
ifneq ($(filter default undefined,$(origin AS)),)
AS := admin
endif
ENV ?= local

.PHONY: api sdk-call seed-roles roles-check
# One account per member role (admin, builder, approver, viewer, chat_user) on the install ENV names. A local or preview
# stack runs in dev mode, where platform-service seeds them at boot, so there the seed has nothing to make and both
# targets prove each signs in. On staging the accounts are real ones kept in ~/.config/ops-ai/staging-roles.env.
ROLE_ACCOUNTS := $(ROOT)/deploy/fly/role_accounts.py
seed-roles: ## make seed-roles [ENV=staging]: make the role accounts the install lacks, then sign in as each; safe to run again; make up and stg-deploy run it
ifeq ($(ENV),staging)
	@. $(ROOT)/deploy/fly/stg_env.sh; uv run --quiet --project $(ROOT) python $(ROLE_ACCOUNTS) seed --generate \
	  --platform "https://$$STG_APP.fly.dev/api/platform" --admin-env "$$stg_conf/staging-admin.env"
else
	@python3 $(ROLE_ACCOUNTS) seed --dev --platform "$(OPS_PLATFORM_URL)"
endif

roles-check: ## make roles-check [ENV=staging]: sign in as each member role and check the role it holds; reads only
ifeq ($(ENV),staging)
	@. $(ROOT)/deploy/fly/stg_env.sh; uv run --quiet --project $(ROOT) python $(ROLE_ACCOUNTS) check --platform "https://$$STG_APP.fly.dev/api/platform"
else
	@python3 $(ROLE_ACCOUNTS) check --dev --platform "$(OPS_PLATFORM_URL)"
endif

api: ## make api GET /v1/me AS=<role>|<org>/<role>|james|<email> [Q='pageSize=5'] [BODY='{}'] [TEAM=] [SVC=] [ENV=staging]: signs in for real, prints the answer
	@[ -n "$(word 2,$(API_WORDS))" ] || { echo "make api: name the method and path, e.g. make api GET /v1/me AS=viewer" >&2; exit 2; }
	@uv run --quiet python scripts/api_as.py api $(word 1,$(API_WORDS)) '$(word 2,$(API_WORDS))$(if $(Q),?$(Q))' --as '$(AS)' --env $(ENV) \
		$(if $(BODY),--body '$(BODY)') $(if $(TEAM),--team $(TEAM)) $(if $(SVC),--service $(SVC))

templates-load: ## Give a team written templates from files through the API (AS=, TEAM=, ENV=staging; FILES='a.json b.json', default scripts/sample-team/templates); a second run changes nothing
	@uv run --quiet python scripts/load_templates.py $(FILES) --as '$(AS)' --env $(ENV) $(if $(TEAM),--team $(TEAM))

sdk-call: ## make sdk-call CALL='ops.raw.platform.me_get()' AS=<role> [TEAM=] [ENV=staging]: one Python SDK call as that dev user
	$(call need,CALL,CALL='ops.raw.platform.me_get()')
	@uv run --quiet python scripts/api_as.py sdk '$(CALL)' --as '$(AS)' --env $(ENV) $(if $(TEAM),--team $(TEAM))
