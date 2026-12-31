# Make

Status: current, 2026-11-06. Describes how `make` is organised in this repo and the commands for daily work. Update it in the
same change as any Makefile.

## Layering

| Layer | File | Owns |
|---|---|---|
| Orchestration | `Makefile` | `help`, `install`, `verify`, `clean`; includes the fragments below. No service logic |
| Concerns | `make/*.mk` | One fragment per concern; each target is defined in exactly one fragment |
| Services | `services/<x>/Makefile`, `apps/console/Makefile` | The same verb set everywhere; root targets reach them with `$(MAKE) -C` |
| Process manager | `scripts/stack.sh` | Starts, stops, probes and tails the background processes for `make up` |

Every Makefile, root or service, includes `make/env.mk` first (service Makefiles through `make/service-common.mk` or
`make/service-stub.mk`), so a port or `OPS_PORT_OFFSET` set on the command line means the same wherever it is typed.

## One stack per machine

One stack runs on a machine, on the fixed ports below, from whichever checkout of the repository last ran `make up`.
Its pids, logs and state (`.run/`, `.logs/`, `.data/`) live in the main checkout, which
every worktree of the repository shares, so a stack started from another worktree replaces it instead of running
beside it. Plugins are the exception: a stack loads the `plugins/` of the checkout it runs from.

| Command | What it does |
|---|---|
| `make up` | Runs the stack from this checkout: migrates, then restarts each service whose process runs another checkout's code or another commit's (`.run/<svc>.rev` records both at start), and starts what is down |
| `make review BRANCH=<name>` | Fetches the branch, checks it out detached in the review worktree beside the main checkout (`<main checkout>-review`, made on first use, its `.env` copied from the main checkout), installs, then runs `make up` there. Your own checkout and branch stay as they are; it refuses when the review worktree has uncommitted changes. `make up` in your checkout moves the stack back |
| `make wt BRANCH=<name>` | A preview: a worktree under `../ops-ai-worktrees/<name>` and its own stack on port offset 36000, 37000 or 38000 (console :39016, :40016, :41016; every port stays below 49152, where macOS hands out ports to servers bound to port 0), installed from the user-wide pnpm and uv caches. At most three run; a fourth is refused naming them. `make down` in another checkout never touches it |
| `make wt-list` | Each preview's branch, console URL and age; rewrites a page listing them, `.run/previews.html` by default (`PREVIEW_PAGE=` another path) |
| `make wt-stop BRANCH=<name>` | Stops that preview by its pids and compose project and drops that offset's database volume (`ops-runtime-<offset>_ops-runtime-pgvector`, by exact name); the worktree stays |
| `make review-develop` | Checks the review worktree out at the latest `origin/develop` and restarts the :3016 stack from it (`AUTH=platform OPS_CONSOLE_PORT=3016 make restart`), then prints `:3016 now <sha>`. Restart only: no reset, the database stays. A failed fetch stops it with a non-zero exit before the checkout. When the worktree is already at `origin/develop` after the fetch it prints `make review-develop: :3016 already at <sha>` and does nothing else. Refuses when the review worktree is missing or has uncommitted changes; `DRY_RUN=1` prints the steps. Unlike `make review BRANCH=<name>`, which makes the worktree on first use, copies `.env`, takes any branch and runs `make up`, it only follows develop in a worktree that already exists and runs `make restart`, so a timer can call it without bouncing :3016 when nothing changed |
| `make review-main` | The same for `origin/main` |
| `make test PKG=<folder>` | One member's tests (`T=` some files), on a throwaway database of its own on the stack's PostgreSQL; with no `PKG`, the suites of what changed since `origin/develop` (`scripts/verify-changed.sh`). A test still running after `OPS_TEST_HANG_SECONDS` (300; 0 turns it off, and a test that stopped at a debugger prompt is no longer watched) ends the run, in every service but runner-service and in no package suite: the output names the test each worker was in and prints what every PostgreSQL connection to the test databases waits for (state, wait, lock and table, never a statement), and its last line is the path of the file holding the same (`ops_store.hang_watch`). A run on workers passes `--max-worker-restart 0`, so a worker that ended is not replaced and the first hang is the one reported |

A branch made before this change has the old make files, which refuse to run a stack from a worktree: merge `main`
into it before reviewing it.

## Fragments

| Fragment | Targets | Owns |
|---|---|---|
| `make/env.mk` | none | Ports (overridable defaults), `OPS_PORT_OFFSET`, compose project, the stack's state folders in the main checkout, the `OPS_*` the services read derived from the ports, the help formatter |
| `make/dev.mk` | `up`, `down`, `restart`, `health`, `logs`, `ports`, `converter-up`, `converter-down`, `api`, `sdk-call` | The local stack through `scripts/stack.sh`; one route or SDK call as a seeded person (`scripts/api_as.py`) |
| `make/cli.mk` | `<area>-<verb>` (`chat`, `kb-*`, `apps-*`, `tools-*`, `runs-*`, `tasks-*`, `cases-*`, `files-*`, `documents-*`, `people-*`, `models-*`, `memories-*`), `test-data-clean` | The `opsai` command (`sdk/python`) as a seeded person (`AS=`); the list: `make/CLAUDE.md` |
| `make/db.mk` | `db-up`, `db-down`, `db-shell`, `db-reset`, `migrate`, `migration` | Compose (PostgreSQL, OPA) and Alembic |
| `make/db-scripts.mk` | `db-ddl`, `db-upgrade-sql`, `db-drift`, `db-release`, `db-scripts-proof`; `mssql-remote-up`, `-test`, `-sweep`, `-down` | The schema as scripts a DBA applies (`deploy/database/schema.py`, `docs/deploy/database.md`); the shared SQL Server on Fly for both-database tests from a Mac (`deploy/database/mssql_remote.sh`) |
| `make/services.mk` | `<verb>-<svc>`, generated | `SERVICES`, each service's folder, `SERVICE_VERBS`; one rule template expanded per pair |
| `make/console.mk` | `console-install`, `dev`, `dev-runtime`, `console-verify`, `console-test` | The console in the foreground; one console or embed unit test file |
| `make/checks.mk` | `checks`, `checks-list`, `ci-local` | The one list of standards checks (`CHECKS`): what `python-verify`, the two CI `checks` jobs (each `CHECKS_PART=i/2`, half the list by seconds), `verify-changed.sh` and pre-commit (`STAGED=1`, with `STAGED_FILES=`) run; `PY`, `PYTEST` and `LINT_IMPORTS` name the tools |
| `make/python.mk` | `python-install`, `python-verify`, `python-lint`, `python-pool`, `python-checks`, `python-scripts`, `test` | The uv workspace: ruff and pyright on `packages/`, then each service's verify with model keys unset; the four `python-*` pieces run alone as the repo job's matrix entries in CI |
| `make/docs.mk` | `docs-verify`, `docs-guides-check` | `scripts/check-docs.mjs`, `scripts/check-guides.mjs` |
| `make/sdk.mk` | `sdk`, `sdk-verify`, `sdk-check` | The SDKs in `sdk/`: regenerate, the drift check and both test suites (in `verify`), and the install smoke plus the examples on `make up` |
| `make/usecase.mk` | `usecase-test`, `usecase-watch`, `usecase-list`, `usecase-show`, `usecase-coverage`, `usecase-new`, `usecase-runner-test` | Calls `scripts/usecase.mjs` (`packages/usecase-runner`); use-case ports and database `OPS_USECASE_*`. Registry and rules: `docs/usecases/README.md` |
| `make/git.mk` | `commit`, `commit-hunks`, `review`, `builder-watch`, `lane` | Committing named files through the hooks, the review worktree and a lane's worktree |
| `make/plugins.mk` | `plugins-sync`, `plugins-bump` | Putting the plugins `deploy/plugins.json` pins into `OPS_PLUGINS_DIR`, and moving the pins |
| `make/agents.mk` | `agent-review-context`, `agent-test-audit`, `agent-ui-walk`, `agent-canary`, `agent-canary-score`, `agent-scripts-test` | The agent scripts in `scripts/agents/` (`CONTRIBUTING.md` "Agents and their scripts"); every path they use comes from `.claude/project-profile.md` |
| `make/videos.mk` | `video-seed`, `video-rehearse`, `video`, `video-check`, `video-clean`, `video-scrub`, `video-publish` | The demo-video scripts in `scripts/videos/` (`docs/guide/demo-videos.md`), including each take's findings file and the check that fails on a bug or privacy finding; they call the running stack and never start, stop or reset it |
| `make/experiments.mk` | `experiment` | Runs `services/agents-service/experiments/e<n>_*.py` on the scripted model |
| `make/service-common.mk` | `help`, `stop`, `logs`, `health` | Included by running services' Makefiles: the verbs that act on the `make up` process |
| `make/service-stub.mk` | the whole verb set | Included by planned services' Makefiles: every verb answers "not started" unless the Makefile defines it (`OWN_VERBS`) |

## Service verb set

Every service Makefile answers these. `make -C services/<x> help` lists them.

| Verb | agents-service | tools-service | platform-service | models-service, kb-service | console | files-service |
|---|---|---|---|---|---|---|
| `install` | `uv sync --frozen` | `uv sync --frozen` | `uv sync --frozen` | `uv sync --frozen` | `pnpm install` at the root | own `uv sync` |
| `run` | foreground on 8700 | foreground on 8720 | foreground on 8710 and 8711 | foreground on 8730 and 8740 | `next dev` on 3016 | foreground on 8750 |
| `stop` | stops the `make up` process | same | same | not started | same | stops the `make up` process |
| `test` | pytest (needs `db-up`) | gateway tests in agents-service | pytest (needs `db-up`) | pytest (needs `db-up`) | none yet, says so | pytest (needs `db-up`) |
| `lint` | ruff format and check | ruff | ruff | ruff | standards check | ruff |
| `typecheck` | strict pyright | strict pyright | strict pyright | strict pyright | `tsc --noEmit` | pyright |
| `verify` | lint, typecheck, db-up, test, standards | lint, typecheck, test | lint, typecheck, test, OpenAPI check | lint, typecheck, test, OpenAPI check | tsc and standards | lint, typecheck, test, OpenAPI check |
| `migrate` | Alembic upgrade head | runs agents-service's | own chain (`alembic_version_platform`) | own chains (`alembic_version_models`, `alembic_version_kb`) | none | own chain (`alembic_version_files`) |
| `logs` | tails `.logs/agents.log` | `.logs/tools.log` | `.logs/platform.log` | not started (kb: `make logs SVC=kb` from the root) | `.logs/console.log` | `.logs/files.log` |
| `health` | probes `/health` | probes `/health` | probes `/health` | not started (kb: `make health` from the root) | probes `/health` |
| `clean` | caches | caches | caches | caches | `.next` build directories | caches |

`make up` starts every service, the workflow worker, the console and embed app, models-service and the dev fakes
(the fake model, the fake bank and the fake apps). `services/hitl-service` holds only a stub `Makefile`
and `README.md`; the service was removed on 2026-10-16, and Reviews move into the `ops_hitl` package.

A service is stale when its process runs from another checkout, when its code differs between the commit it started on and HEAD (its own folder, `packages/` and `uv.lock` for a Python service; `package.json`, the Next config and `pnpm-lock.yaml` for the console and embed app, whose sources `next dev` reloads), or, for a Python service, when it started before the last migration landed: `make migrate` records each chain's revision in `.run/db-heads` and touches `.run/migrated-at` when one moved. `make up` stops stale processes before and after migrating, then starts them.

Before a local use-case run (`usecase-test`, `usecase-run`, `usecase-batch`) and before `agent-ui-walk`, `scripts/stack.sh head-fresh` (skipped by `agent-ui-walk ORIGIN=<url>`, which walks a console this checkout did not start) prints one line a hand-back can quote: `FRESH=1 stack serves <sha>`, or `FRESH=0 <svc> …` for each running service that started from another checkout, on another commit (any commit, docs included), or with no record of its start. A stack that another checkout started is always refused (the run would prove that checkout's code): start the tree's own with `make up OPS_INFRA=shared OPS_PORT_OFFSET=<N>` and run the use cases with the same offset. A box runs use cases in `~/uc` against the stack started from `~/ops-ai`, so `sprite-lane.sh` sets `OPS_STACK_TREE=~/ops-ai`, the one other tree accepted; unset (a Mac) nothing else is. A stack on another commit only warns, since most use cases start their own stack; `OPS_REQUIRE_FRESH=1` refuses that too. It prints nothing when no stack runs, and `ENV=staging` skips it.

Feedback button: run the ui-feedback collector (`node ~/.claude/skills/ui-feedback/collector.mjs`) before `make up` or the docs `pnpm dev`; development only, a production build never shows it.

## Naming rules

| Rule | Example |
|---|---|
| Verb first, then the noun | `db-up`, `run-agents`, `usecase-test` |
| Per-service variants take `SVC=` | `make logs SVC=agents`, `make restart SVC=tools` |
| Generated per-service targets are `<verb>-<svc>` | `test-agents`, `verify-tools`, `run-console` |
| `OPS_PORT_OFFSET=<n>` adds n to every default port, for a machine whose defaults another program holds | `make up OPS_PORT_OFFSET=30000`; its own compose project (`ops-runtime-<n>`) and state folders (`.run/offset-<n>`, `.logs/offset-<n>`, `.data/offset-<n>`) |
| `OPS_INFRA=shared` shares the default stack's containers | `make up OPS_INFRA=shared OPS_PORT_OFFSET=N` (`make wt BRANCH=x OPS_INFRA=shared` passes it on to the preview's stack) skips `db-up`/`db-down`, keeps the postgres, OPA and mail ports at their base values on localhost and uses its own database `ops_runtime_<N>`, which `make up` creates when missing and `make reset-db` drops and rebuilds; the name is always this stack's, whatever `OPS_DATABASE_URL` the environment holds, and `schema_sync.py` (which reads `OPS_INFRA` and `OPS_PORT_OFFSET` from its environment, as `make` exports them) refuses any other stack database. The offset is one word of digits with no leading zero and not 0, checked on every goal except `wt`, `wt-list` and `wt-stop` used alone. `schema_sync.py --reset` takes only `make reset-db`'s flag and never a runner database (`ops_test_*`, `ops_usecase*`); `db-move-image` is refused. `db-shell` and `usecase-reset` use the default stack's postgres container. The fake bank runs as a process. One set of containers per machine; the default stack must be up first |
| `MONO=1` runs seven Python services and the worker as one process | `make up MONO=1` starts `python -m ops_mono` (`services/mono`) in place of eight of the nine processes. The runner executes code a team wrote and holds no key and no database login, so it stays a process of its own in this mode too and never shares memory with the other services' keys. Every service on its own port with its own settings, keys and database login, read from one file per service that `scripts/stack.sh` writes in `.run/mono/` from the same words each service's own command passes it, and each pool keeping 2 connections and opening 8 more under load (5 and 10 in a process of its own). Measured on one machine with the runner's own process counted, idle and during a use case: 687 MB and 719 MB against 1469 MB and 1533 MB. The files in `.run/mono/` hold keys, so `make down` removes them. That each service uses its own database login is proven by a test of the settings it reads, not on two real logins; a value in a service's file without the `OPS_` prefix does not reach a library that reads the process environment. Only `make up` reads `MONO` (the command line, the environment or `.env`): every other target works on the stack in the mode it was started in, which `scripts/stack.sh mode` prints, and reads `MONO` only when nothing was started. `make up MONO=0` goes back to a process each, and either way `make up` first stops what the other mode left running, the one process included when its pid file was lost. `make restart SVC=<a Python service>` restarts the one process, says so in one line that names every service restarting with it, and migrates and records all seven services' chains, since the start runs them all (`scripts/stack.sh migration-dirs`); `make -C services/<x> stop` names what stops with it the same way, and `make down` says which mode it stopped; `make logs SVC=kb` picks kb-service's lines out of `.logs/mono.log` by the service name every line carries, and `SVC=mono` shows them all. The worker inside the process starts when `make up` has seeded the mailboxes, as its own process does. No automatic run starts the seven real services in one process; only `make up MONO=1`, by hand, does. For a small install or a development machine: one event loop serves every port, so slow synchronous work in one service holds up the others (the log line `loop_held` names where), and scaling stays a process per service |
| `OPS_INFRA=external` uses side containers | `make up OPS_INFRA=external` skips `db-up`/`db-down` and points the database, OPA and mail hosts at compose service names; the fake bank is the compose sidecar `api.bank.test`, not a process in the workspace |
| Any one port moved, the services and console follow | `make up OPS_AGENTS_PORT=8750` (or set it in the environment); every `OPS_*_PORT` in `make/env.mk` is a default, not a constant |
| A target lives in one fragment only; others call it | `migrate` is in `db.mk`; `up` calls it after the schema step |
| Every public target has a `## ` comment; `##@` starts a help group | `make help` reads them |

## Environment

Secrets come from the environment or from a gitignored `.env` at the root (copy `.env.example`); make loads it and exports every line to the services, the console and the use-case runner. A secrets-manager wrapper (`<wrapper> -- make up`) works the same way and wins over the file.

| Optional: `OPS_SECRETS_CMD` | What it does |
|---|---|
| Set it to your secrets manager's export, one that prints `KEY=value` lines, for example `OPS_SECRETS_CMD="<your secrets manager> export --format dotenv"` | `make` runs it once per run and exports the keys. Order: your shell environment, then the command, then `.env`, then `.devcontainer/.env.local`. Unset: nothing changes. `OPS_NO_SECRETS_CMD=1` turns it off. A failing command prints one warning line and make goes on. `make print-env-check KEYS='A B'` shows which names are set, never values |

`.env` still replaces a same-named key from your shell environment; keys from the command never do.
Services read `OPS_*` (`packages/ops_service_kit/src/ops_service_kit/settings.py`); make sets the `OPS_*`
values below. The prefix was `OPS_RUNTIME_` before the service rename: rename any `OPS_RUNTIME_*` variable in your
shell or secrets manager to `OPS_*`.

| Name | Default | Set by | Read by |
|---|---|---|---|
| `OPS_PORT_OFFSET` | 0 | you | `make/env.mk`: added to every default port; names the compose project and state folders when not 0 |
| `STACK_HOME` | the main checkout (first entry of `git worktree list`) | `env.mk` | `stack.sh`: where the stack's state lives |
| `OPS_INFRA` | unset; `external` in a devcontainer; `shared` for an offset stack you choose | you or `.devcontainer/devcontainer.json` | `env.mk`, `db.mk`, `stack.sh`, `preview.py`: both values skip `db-up`/`db-down`. `external` sets `OPS_DATABASE_URL`, `OPS_TEST_DATABASE_URL`, `OPS_OPA_URL`, `OPS_SMTP_HOST`, `OPS_GREENMAIL_HOST`, `OPS_MAILPIT_HOST` to the compose service names and skips the in-process fake bank (the compose sidecar is `api.bank.test`). `shared` keeps those on localhost at the base ports and sets the database to `ops_runtime_<offset>` |
| `OPS_FAKEAPPS` | unset: `make up` starts the fake SharePoint and Confluence (`services/tools-service/scripts/fake_apps`) and tools-service reaches them under the apps' own names | you | `stack.sh`, `box-setup.sh`: `off` starts none and maps no name. While they run, `graph.microsoft.com` and `login.microsoftonline.com` reach the fake from this machine, so turn them off and `make restart SVC=tools` to connect a real Microsoft account. With `OPS_INFRA=external` they run only where a box set them up |
| `OPS_FAKE_APPS_PORT`, `OPS_FAKE_APPS_CONTROL_PORT` | 8747, 8748 | `env.mk` | `stack.sh`, `make fake-apps`: the apps on https on the private address, and their control route on loopback |
| `OPS_COMPOSE_PROJECT` | `ops-runtime` (`ops-runtime-<offset>`) | `env.mk` | `docker compose -p` |
| `OPS_CONSOLE_PORT`, `OPS_CONSOLE_RUNTIME_PORT` | 3016, 3017 | `env.mk` | `stack.sh`, console Makefile |
| `OPS_AGENTS_PORT`, `OPS_TOOLS_PORT` | 8700, 8720 | `env.mk` | `stack.sh` |
| `OPS_FILES_PORT` | 8750 | `env.mk` | `stack.sh` (files) |
| `OPS_OPA_PORT`, `OPS_PG_PORT` | 8181, 5477 | `env.mk` | `stack.sh`, `deploy/compose/compose.yaml` |
| `OPS_LOG_DIR`, `OPS_RUN_DIR`, `OPS_DATA_DIR` | `.logs`, `.run`, `.data` in the main checkout (`/offset-<n>` appended) | `env.mk` | `stack.sh`, which also points the services' `OPS_FILES_DIR`, `OPS_KB_FILES_DIR`, `OPS_RUNNER_CACHE_DIR`, `OPS_MAIL_FAKE_OUT_DIR` there, and `OPS_PLUGINS_DIR` at the running checkout's `plugins/`, unless `.env` sets them |
| `OPS_READY_TIMEOUT` | 90 | you | `stack.sh up` wait |
| `OPS_CONSOLE_DIST_DIR`, `OPS_EMBED_DIST_DIR` | `.next` | the use-case runner, for its own build; a use case that starts its own stack (uc-111: `.next-own-stack`), because Next's dev server locks its build folder and a second one in the same folder exits. Each folder's type globs go in the app's `tsconfig.json` (`scripts/tests/test_usecase_own_stack.py`) | `apps/console/next.config.ts`, `apps/embed/next.config.ts` |
| `OPS_GATEWAY_URL` | tools-service on `OPS_TOOLS_PORT` | `stack.sh` (agents and worker) | agents: tools come from and run through tools-service; agents are seeded from `services/agents-service/seed/` |
| `OPS_PORT`, `OPS_GATEWAY_PORT` | 8700, 8720 | settings default; `env.mk` from the ports | agents, tools |
| `OPS_DATABASE_URL` | `postgresql+asyncpg://ops:ops@localhost:5477/ops_runtime` | settings default; `env.mk` from `OPS_PG_PORT` | agents, tools, Alembic |
| `OPS_TEST_DATABASE_URL` | `…/ops_test_r<make pid>_<hex>`, one per make run so two runs never share one; `test_db.py` drops finished runs' databases first; a caller's explicit `OPS_DATABASE_URL` wins | `env.mk` | `make test`, every service `test` target and `python-verify`, through `scripts/test_db.py`, which creates and migrates it. The store conformance suites run beside it on `<that database>_conformance` (`packages/ops_store` `backends()`), created on first use, so a session that sets its own test database also gets its own conformance database |
| `OPS_OPA_URL` | `http://127.0.0.1:8181` | settings default; `env.mk` from `OPS_OPA_PORT` | tools |
| `OPS_CORS_ORIGINS` | console ports 3016, 3017 | settings default; `env.mk` from the console ports | agents |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | unset; in a worktree, `OPENAI_API_KEY` from the main checkout's `.env` | your secrets manager | agents (chat); unset by `verify` and by `experiment`; `make/env.mk` reads only that one key from the main checkout's `.env` |
| `DEMO_MODEL` | `fake` | you, on the command or in `.env` | `make up`, `sample-team`, through `scripts/demo_model.py`; a model id puts the stack on a paid model (`DEMO_FAST_MODEL`, `DEMO_CHAT_MODEL` choose its other two); `make demo-model` names the model of one alias by hand, and with `OPENAI_API_TYPE` or `OPENAI_API_BASE` set aliases that follow them may be paid with no name. `make up` ends by naming every alias that may be paid |
| `NEXT_PUBLIC_OPS_CHAT_API_URL` | agents URL | `stack.sh`, console `run` | console |
| `KEEP_DB`, `RESET`, `ADOPT_DB`, `CONFIRM`, `FOLLOW`, `NAME`, `UC`, `LAYER`, `E`, `ARGS`, `APPROVED_REAL_CALLS`, `BRANCH`, `PKG`, `T` | unset | you | `down`, `up`, `reset-db`, `logs`, `migration`, `usecase-test`, `experiment`, `review`, `test`; `KEEP_DATA` is accepted and changes nothing; `ADOPT_DB=1` lets `make up` with `OPS_INFRA=shared` use an `ops_runtime_<offset>` database another checkout made or last used (each worktree shares the offset's run folder, which records the checkout), which otherwise stops; `RESET=1` with it starts that database empty |
| `REVIEW_DIR` | `<main checkout>-review` | `git.mk` | `make review` |
| `SERVICE`, `TITLE` | unset | you | `usecase-coverage`, `usecase-new` |
| `OPS_USECASE_AGENTS_PORT`, `OPS_USECASE_TOOLS_PORT`, `OPS_USECASE_MODELS_PORT`, `OPS_USECASE_CONSOLE_PORT`, `OPS_USECASE_DB` | a free port each, and a database `ops_usecase_r<pid>_<hex>` created and dropped by the run | `packages/usecase-runner` (`isolation.ts`) | use case scripts |

## One stack, many sessions

| Gotcha | Rule |
|---|---|
| `db-up` never recreates a running PostgreSQL or OPA (`--no-recreate`) | Every checkout, worktree and verify export shares the `ops-runtime` compose project, and OPA mounts the policy folder by path; a recreate from another checkout re-mounted OPA there and dropped the review key, so every approved write was refused. After changing `compose.yaml`, recreate on purpose with `docker compose -p ops-runtime -f deploy/compose/compose.yaml up -d --force-recreate` from the main checkout |
| The live service's timer poller claims timers on whatever database it runs on | Tests never share a database with a running stack: `make test` and `make verify` use `OPS_TEST_DATABASE_URL`, and `scripts/test_db.py` refuses `ops_runtime` |
| Use-case runs from two sessions shared database `ops_usecase` and ports 8790 to 8792, so one run's services or rows broke the other's checks | Each `make usecase-test` picks its own free ports and creates its own database, dropped when it ends; set `OPS_USECASE_*` only to pin one, and `make usecase-reset` drops what a killed run left |
| Every tools-service start writes its review key and gateway policy into the OPA it is given, so with one OPA on :8181 a dev stack, another session's use case or a tree with a different policy rewrote them under a running suite, and the suite's approval tokens were refused ("not signed by the review service") | The gateway tests (agents `tests/gateway`, `tests/conformance`, tools-service `tests/`) and the use-case harness's `tools()` each start a private OPA container on a free port (`ops_service_kit.opa_server`), or with `OPS_INFRA=external` a process of their own when an `opa` program is on PATH (without one they share the side container); only the live stack uses :8181 |
| A check ran `make verify` in a tree where other sessions held uncommitted edits, so their work turned the check red | `scripts/verify-head.sh` runs `make verify` on an export of HEAD with its own test database (dropped at exit); setup takes about 10 s |
| The commit hook checks a copy of the staged tree, which is a whole uv workspace; with the checkout's `.venv` linked into it, a uv call there reinstalled every member pointing at the copy, which the hook then deleted | The copy gets no `.venv`; its Python checks run on the checkout's own interpreter, and `UV_NO_SYNC=1` keeps any uv call from installing (`scripts/tests/test_verify_staged.py`) |
| The Python services do not reload code, so after a migration the database ran a newer schema than a running agents-service (forced RLS on the run tables), and chat broke until a restart; a switch to an older branch left services on the newer code, since their start time was after its commits | `make up` stops each service whose recorded checkout or commit differs from this one in its code, or that started before the last migration, migrates, then starts them (about 5 s). `make migrate` refuses while one is stale and prints `run make up` (`scripts/tests/test_make_stack.py`) |
| `make restart SVC=tools` started tools-service on code whose migration had not run, and it crashed on a missing column until the chain was applied by hand | `make restart` applies the service's own chain between stop and start (every chain when no `SVC` is named), as `make up` does; the console has none |
| A database built by other code (another session's newer migrations, an edited chain) breaks a service that did not create it, and dropping it to recover signed everyone out and lost their data | `make up` migrates every chain in place (`scripts/schema_sync.py` reports a chain behind and continues); a chain the database holds at a revision this checkout lacks stops `make up` with the chain named and changes nothing. A version table holds only the head, so `make migrate` also keeps the revisions that ran in a comment on each version table; a database that never ran a revision its chain now puts before its head (a migration moved to follow others after the database ran it) stops `make up` the same way, naming the revisions and giving `make reset-db` for the stack, and a `make migrate` that finds the skip stops `make up` with that named, not as a failed migration. `scripts/schema_sync.py --begin` runs before each migrate and notes each chain's head; `--note` runs after it, also when a chain failed (the chains before it did migrate), and records the revisions this checkout's chain puts between that head and the one the migrate left, only when the record covered the head it began at. A first record is written only for a chain that migrate built from empty. Any other chain without a record it can trust (migrated before the record existed, by a service's own start, or by a checkout without the record) is marked unverified, never recorded as complete, so `make up` warns on every run until `make reset-db`. `make restart` migrates and records, without the stop check before it, and a record that stops short of the database's head (another checkout's older code migrated it) is reported as unable to judge. The record is a PostgreSQL comment, so staging, customer installs and SQL Server get only the CI check (`migration-parents`), and a restore that drops comments (`pg_dump --no-comments`) loses it. `make db-move-image` moves the data to a new PostgreSQL image by dump and restore, leaving the old volume. Only `make reset-db` (or `make up RESET=1`) drops the database: it stops this stack's Python services, drops and recreates it, and migrates from empty, asking first (`CONFIRM=yes`). uc-111 proves a person stays signed in across `make up` |
| Migration chains until launch | Each service's chain stays the one place its DDL lives (RLS, roles, functions, in order). No new downgrade code and no down-then-up tests until launch; at launch each chain is squashed into one initial revision |

## Logs and pids

| Path | Holds | Git |
|---|---|---|
| `.logs/<svc>.log` | stdout and stderr of the `make up` process | ignored |
| `.run/<svc>.pid` | its pid; `stop` kills the process group | ignored |
| `.run/<svc>.rev` | the checkout it runs from and the commit it started on | ignored |
| `.logs/offset-<n>/`, `.run/offset-<n>/` | the same for `OPS_PORT_OFFSET=<n>` | ignored |

All of these are in the main checkout, whichever worktree runs the stack.

`make up` starts only what is not already listening. A port held by a process it did not start is reported
(`3016 already served by pid N, skipping console`) and left alone; `make down` stops only processes with a pid file.
`make health` shows, per row, whether the listener belongs to `make up` or to another process. It and `make up` then warn
of every model alias and connection that calls somewhere other than this machine (`scripts/model_check.py`). Run by
itself, that script exits 1 when something does and 2 when it could not read.

## Ports

| Process | Port |
|---|---|
| Console (`make up`, `make dev`) | 3016 |
| Console with runtime chat (`make dev-runtime`) | 3017 |
| Embed app | 3020 |
| Agents service | 8700 |
| Platform service | 8710, 8711 |
| Tools service | 8720 |
| Models service | 8730 |
| KB, files, documents services | 8740, 8750, 8760 |
| Code runner | 8770 |
| Converter container (`make converter-up`) | 8780 |
| API reference page | 8799 |
| OPA | 8181 |
| PostgreSQL | 5477 |

`OPS_PORT_OFFSET=<n>` adds n to each (a tenth of n to the mail servers' ports), with its own compose project and
data volume.

## What you type

| Task | Command |
|---|---|
| First setup | `make install` |
| Start everything | `<wrapper> -- make up` |
| Try a branch on the same ports | `make review BRANCH=<name>`; `make up` in your checkout moves the stack back |
| Start inside a devcontainer | `make up OPS_INFRA=external` |
| Is it up | `make health` |
| Watch one service | `make logs SVC=agents` |
| Restart after a settings change | `make restart SVC=agents` |
| New migration, then apply | `make migration NAME="add cases"` (`SVC=kb` for another service; the id is `20261122_1405_add_cases`, a UTC timestamp, so two branches never take one number) then `make migrate` |
| Before pushing | `make test` (what changed since `origin/develop`); the hosted run gates |
| One package's or service's tests | `make test PKG=packages/ops_access` or `make test PKG=services/agents-service` |
| Tests of what changed since `origin/develop` | `make test` |
| Run the core and impacted UI use cases (about 10 minutes, one line per use case) | `make uc-impacted` |
| Run an experiment | `make experiment E=1` |
| Stop everything | `make down` (`KEEP_DB=1` keeps PostgreSQL and OPA) |

## Salesforce test sign-in

A chat script that needs a person signed in to Salesforce, or signed out and back in, runs with nobody at a browser.
The test sign-in uses Salesforce's OAuth 2.0 JWT bearer flow (RFC 7523) against an org you own.

| Task | Command |
|---|---|
| Sign a person in from keys in `.env` | `make sf-signin-env AS=<person>` |
| Keep a person's own sign-in, sign them out here, put it back | `make sf-signin-save AS=<person>`, `make sf-signin-remove AS=<person>`, `make sf-signin-restore AS=<person>` |
| Put the meeting flows' sample records in the org, or take them out | `make demo-org-seed AS=<person>`, `make demo-org-remove AS=<person>` |

`sf-signin-env` reads four keys from the stack's `.env` by name and prints none of their values:

| Key | Holds |
|---|---|
| `SF_TEST_CLIENT_ID` | The Consumer Key of an External Client App (or connected app) with the JWT Bearer Flow on |
| `SF_TEST_USERNAME` | The org user the test acts as: the Username in Setup › Advanced User Details, which is not always the email |
| `SF_TEST_JWT_KEY_FILE` | The private key whose certificate is uploaded to that app |
| `SF_TEST_LOGIN_URL` | Optional; `https://login.salesforce.com` by default, `https://test.salesforce.com` for a sandbox |

Setting up the app in Salesforce:

| Step | Where |
|---|---|
| 1. Make a key pair and a self-signed certificate | `openssl req -x509 -newkey rsa:2048 -nodes -keyout sf-jwt.key -out sf-jwt.crt -days 365 -subj "/CN=ops-ai-test-signin"`; keep the key outside the repository, mode 600 |
| 2. Create the app | Setup › External Client App Manager › New External Client App; enable OAuth with any callback URL |
| 3. Choose scopes | **Manage user data via APIs (api)** and **Perform requests at any time (refresh_token, offline_access)**. Salesforce refuses the JWT flow without the second, though the flow returns no refresh token |
| 4. Turn on the JWT flow | Flow Enablement › **Enable JWT Bearer Flow**, and upload `sf-jwt.crt` |
| 5. Pre-authorize the user | Policies › Permitted Users: **Admin approved users are pre-authorized**, then add the user's profile under Select Profiles |
| 6. Copy the Consumer Key | Settings › OAuth Settings › **Consumer Key and Secret** |

The JWT flow returns no refresh token, so the sign-in lasts as long as the org's session timeout (about an hour); run
`make sf-signin-env` again after it ends. The person is found the way `opsai --as` finds them, so these targets run
only against a local stack. A chat that saves really writes to the org, so use an org that holds test data only.

## Departures from the sibling platforms

| Sibling practice | Here | Why |
|---|---|---|
| Root `help` with `##` comments and `##@` groups | Kept, shared by every Makefile through `env.mk` | One help format everywhere |
| Fragments included by concern | Kept, with `include`, not `-include` | A missing fragment should fail loudly |
| `backend` multi-process with hot reload | Dropped for `up`: plain background processes, foreground `run` per service | Two Python services and a console do not need a supervisor; `uv run` and `next dev` already reload where it matters |
| `dev-health`, `dev-logs SVC=`, `backend-down` | Renamed `health`, `logs SVC=`, `down` | One stack, so the `dev-`/`backend-` prefix adds nothing |
| `ISOLATED=1` alternate ports and compose project | Dropped for one stack per machine; `OPS_PORT_OFFSET` remains for a machine whose default ports another program holds | Several stacks at once overloaded the machine, and what ran on :3016 was rarely the branch under review |
| Adopt a server already on the port | Kept as "report and skip", never kill | A port another program holds is not this stack's to stop |
| Logs and pids in the repo | Kept: `.logs/`, `.run/` in the main checkout | Readable by the editor, ignored by git |
| `usecase-test UC= LAYER=` | Kept as the entry point; the runner is `scripts/usecase.mjs` | Same command as on the sibling platforms |
| Secrets through a named wrapper inside make | Dropped: make never calls the wrapper; you run make under it | Keeps the repo free of a vendor name and works with any secrets manager |
| `dashboard`, deploy, promote and release targets | Dropped | Nothing deploys from this repo yet |
| Hand-written per-service pass-throughs | Replaced by generated `<verb>-<svc>` | Adding a service is one line |

## Running CI's steps locally

| Target | What it does | Variables |
|---|---|---|
| `make ci-local` | Runs the jobs CI would run for this change, side by side. `scripts/ci-plan.sh` prints the plan, each job's `if:` in `.github/workflows/ci.yml` is evaluated against it, a matrix job (`service`, `package`) takes its entries from the plan's JSON and runs the step's own `run:` text (the setup action does not run here, so pandoc and Tesseract, without which documents-service's tests fail, come from the host's own package manager), and every other job runs its twins from `scripts/ci_steps.json`. Each job has its own test database (the stack's `OPS_TEST_DATABASE_URL` plus a job suffix) and its own service ports (the stack's plus 100 per job). One table at the end: job, result, seconds, log (`.run/ci-local/<time>/<job>.log`); the last lines of each failed log follow it; exit 1 on any failure. `store-mssql` runs against the shared Fly SQL Server (`deploy/database/mssql_remote.sh up`, then `test`; never `down` or `sweep`, the PM stops it) when the change touches a store, a migration, `ops_store` or `deploy/database/`, and only for the services touched (every service when `ops_store` or the database scripts change). Jobs with no local twin (`release-proof`, `maintainer-review`) are listed as skipped with the reason. The plan reads committed changes: commit first | `BASE` (default `origin/develop`), `JOBS` (default half the cores), `JOB=<ci.yml job>`, `FULL=1` (every job, as `[ci full]`), `PLAN=1` (print the jobs and commands only). A pass reaches `walks.log` only from a full run of the commit that was HEAD when the run started, with no change and no untracked file at the end, planned from a `BASE` that is develop's merge base or an older commit; `JOB`, `RERUN`, `SHARDS`, `BASE=HEAD` and a commit made during the run log nothing. The runner is written out in the recipe, so no variable can stand in for it. The log is per clone: `walks.log` sits in the clone's git directory and is shared by its worktrees, not by another clone or machine |
| `make ci-full-run` | Starts develop's full run when one is owed and nothing has merged to start it: re-runs the newest commit's push run when that commit has had none and the last full run is over 3 hours old or red, otherwise says why not and exits 0 (`scripts/ci_clock.py`); safe to repeat |
| `make test-seconds` | Rewrites `scripts/test_seconds.json`, the seconds each test file and each check takes, from the newest push runs of develop that printed them, red ones included; the test shards, their number and the halves of `checks` and `script tests` follow it. A suite is read only from a run that holds all its parts green. Run by hand, then commit the table | |
| `make gha-verify BRANCH=x` | Starts `verify-full.yml` (the whole `make verify` and the SQL Server tests, as jobs side by side with one `verify` job summing them) on the branch on GitHub, watches the run and, when it is red, prints each failed job with the first error line of its log (`scripts/pr_flow.py verify`). GitHub runs the branch's own workflow file, so a branch cut before the SQL Server job was added runs without it. The SQL Server pass counts are in the job summary; this target prints only green or the failures. Heavy runs happen there, never on a laptop |
| `make requeue PR=N` | Takes pull request N out of the merge queue (GraphQL `dequeuePullRequest`), waits until GitHub reports it out, then asks the review gate `make queue` applies (`pr_status.py review-gate`: a head whose `reviewed` label or review verdict no longer holds is refused, and a label older than the head is given again when a verdict names the head) and turns auto-merge on so it joins the end of the queue when its checks pass (`scripts/requeue.sh`). For a fix pushed to a branch that was already queued, and the command the `queue-failed` hand-off comment names when the retry workflow had no queue token (settings `QUEUE_APP_ID` and `QUEUE_APP_KEY`, see `delivery.md`) |
| `make pr-state N="324 325"`, `pr-gate PR=`, `queue-why PR=`, `prs-since TIME=`, `stg-has PR=`, `stg-sha`, `same-patch A= B=` | Read-only pull request checks from `make/pr.mk` (`scripts/pr_status.py`, one GraphQL query shape): state, draft, head, ci-ok, labels, queue position, how far its base lags develop and files; the QA entry check with failing use cases' first FAIL line; why a PR left the merge queue with each failed check's first error line; PRs updated since a UTC time; whether staging's image sha holds a PR's merge commit; the commit staging runs, with no PR number (the pm hub reads it here); whether two commits carry the same `git patch-id --stable` |
| `make queue PR= SHA=`, `make relabel PR=` | The two that write: `queue` refuses unless the head is SHA, no `hold` label is set, `ci-ok` on SHA is green and the head has a review PASS (no logged `make ci-local` pass is needed), then adds `reviewed` and enqueues once. When the `reviewed` label is older than the head and the queue's age rule would drop it (`pr_flow.py review_problems`, including its develop-only carry-over), `queue` lifts the label and gives it again before the enqueue, because adding a label that is already on makes no new event; it does so only when a verdict line (`Code review at <sha>: pass`) names the head itself, and otherwise refuses with the queue's own words (`reviewed` was given at one time, not after the head was pushed at another), the missing verdict and the fix (a person re-adds `reviewed` after the last push). `relabel` removes a `reviewed` label set before the head's last commit, unless that commit only merged `develop` in and the head's files are what merging `develop` into the reviewed commit gives, nothing else (the queue's rule, `pr_flow.py carried_over`; git older than 2.38 keeps nothing, so the label is removed), and prints the head. Neither waits |
| `make lane LANE=l BRANCH=x` | The lane's one worktree at `ops-ai-worktrees/l` on a new branch off `origin/develop`, or the existing tree switched to the branch once the previous slice is pushed or merged and the tree is clean. The tree stays when a branch merges and takes the next one this way (refused when 6 copies that `scripts/lane.sh` made are already counted: it writes `lane-created` (UTC time) in the copy's git folder, and a copy counts only if that marker is dated on or after `LANE_CAP_SINCE` (2026-12-08), so copies made by hand or before that date never count, and throwaways under .cl/tmp or a scratchpad are excepted; also refused for a lane name with no `epic lane` row in the planning checkout's `config/pm/lanes.tsv`, found through `LANE_PLATFORM` or `git config ops.planning`, one of which must be set), with the tree's own `.venv` built by `uv sync --frozen` and its own `pnpm install --frozen-lockfile --prefer-offline` run unless the tree is installed: a stamp in its git folder, written only after pnpm exits 0 and holding the lockfile it installed, matches the current `pnpm-lock.yaml`, and every app that depends on next reaches a `next` inside the tree (so an install that failed after linking `next` runs again, and so does a branch with another lockfile; pnpm links from its per-user store, so a warm store takes seconds; the links of an older tree that lead out of it are dropped first, because a `next` outside the tree fails Turbopack's root check; the install is refused, naming what runs, while a process has its working directory in the tree or a service of a stack started from it is alive), and the lane written to `.git/lanes.tsv` (`scripts/lane.sh`). The commit hook installs nothing: it links the main checkout's `.venv` into a tree that has none and is no lane's |
| `make lane-close BRANCH=x` | Ends a lane: run it once the last pull request merged and no more work comes to the lane, with the branch its tree is on; between branches the tree stays and `make lane` switches it. First the refusals that do not depend on the preview: the main checkout, a commit on no remote whose content origin/develop does not already hold (a squash merge leaves the branch's commits on no remote once GitHub deletes the branch), and the planning checkout's `scripts/pm/worktree-cleanup.sh --check <tree> --quick` (the kept-trees list, uncommitted or untracked files). Then the branch's preview stops (`preview.py stop`, exact branch), because stopping it drops its database volume. Then `worktree-cleanup.sh --close <tree>`, the one owner of whether a tree may go (processes with files open, container bind mounts, the shared database), removes the tree with `git worktree remove` (never `--force`) and the volumes of its own stacks. Last, `git branch -d` (an unmerged branch stays) and its rows leave `.git/lanes.tsv`. Ignored files (`.logs`, `.data`, `.env`) are listed before removal (`scripts/lane-close.sh`, `scripts/tests/test_lane_close.py`) |
| `make builder-watch` | One row per worktree under `ops-ai-worktrees`: branch, minutes since the last commit, uncommitted files, processes whose working directory is in it, and a state: `running`, `dirty`, `ok` or `stalled` (uncommitted changes, no commit for `STALL_MIN` minutes, default 30, and no process). Exit 1 when any is stalled | `WATCH=<seconds>` prints only the rows whose processes, uncommitted count or state changed; `WORKTREES=<dir>` another folder |
| `make migration` | A new Alembic revision whose id starts with the UTC minute (`20261122_1405_add_cases`), in the chain of `SVC` (default `agents`). Revisions already in the chains keep their ids; `scripts/check_migration_heads.py` still refuses a chain with two heads | `NAME`, `SVC` |

`scripts/ci_steps.py --check`, in `make checks`, fails when ci.yml and the twin list disagree; `scripts/ci_local.py --self-test` plants a failing job and sees it reported red.

### Test databases

`scripts/test_db.py` (called by every service's `make test` and the verify pools) makes each throwaway database with `CREATE DATABASE ... TEMPLATE` from a template that holds the service's chains migrated once: `ops_tpl_<kb|files|documents|base>_<hash>`. The four chains every suite needs share one database with their roles and functions, so a template is per service where the service adds a chain of its own, and `base` for the rest. The hash covers the chains' migrations and `alembic.ini`, their `store` code, and `ops_store`, `ops_service_kit` and `ops_engine`; it changes when any of them does, the template is then built again, and templates with an older hash are dropped. The PostgreSQL is the one `make db-up` starts for the stack (one per checkout's port offset, shared by every run on it). `OPS_TEST_TEMPLATE=0` migrates each database as before. A database that already exists is used again with its rows; `OPS_TEST_FRESH=1` drops it first. Only a database named `ops_test*` is ever dropped, by that switch or by the rebuild of one behind the code; at any other name the run stops. A single test file on a warm template: kb-service 11.7s before, 4.0s after; platform-service 10.4s before, 3.8s after.

SQL Server: `deploy/database/mssql_local.sh` already starts one long-lived container (`--restart unless-stopped`) and CI's per-run container is the job's own service, so nothing changed there.

## Use cases in CI and the quarantine

| Where | What runs |
|---|---|
| Push to develop, and a pull request labelled `ci:full` (`ci.yml` job `usecases`) | Only the use cases the changed files affect, picked by `scripts/agents/affected_usecases.py` through `scripts/ci_usecases.py pick`; `make usecase-pick BASE=` prints the same set. A docs-only diff picks none. A pull request and the merge queue plan none (decided 2026-12-21: they were the queue's heaviest jobs) |
| Nightly (`nightly-usecases.yml`) | Every runnable use case on develop in 8 shards. It records failures in the run summary, an artifact and one issue, and checks `config/quarantine.json` for expired entries, the only run that does, warning 3 days before a date |
| `config/quarantine.json` | A use case (or one layer, `uc-12:ui`) listed with an owner and an expiry date within 30 days runs but does not fail the job. `make quarantine ADD=uc-12 OWNER= UNTIL= WHY= ISSUE=` (the number of the GitHub issue that tracks the fix) and `make quarantine REMOVE=uc-12` edit it; a layer entry covers only that layer, and an entry past its date covers nothing, so the use case gates again and the nightly and `make quarantine CHECK=1` report it; `make checks` checks only the entries' shape. It covers use cases only, not pytest tests |
