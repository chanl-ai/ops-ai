# Make fragments: working rules

Status: current.

The root `Makefile` only includes these fragments, one per concern, and every service Makefile includes `env.mk`
through `service-common.mk` or `service-stub.mk`. Which fragment owns which target, every variable they read and the
one-stack gotchas: [docs/architecture/make.md](../docs/architecture/make.md). `make help` from the root lists every
public target with its `## ` comment. Rules shared with every folder:
[Working in one folder](../CLAUDE.md#working-in-one-folder).

## Changing a fragment

| Rule | Detail |
|---|---|
| One fragment per target | A target is defined in exactly one fragment; others call it (`up` calls `migrate` from `db.mk`) |
| Every public target is documented | A `## ` comment after the target, under a `##@` group; `make help` prints it |
| One target per rule line for help | `HELP_AWK` (`env.mk:138`) matches `^[a-z0-9-]+:.*## `, so a rule that names two targets on one line is left out of `make help`; give each target its own rule and `## ` text |
| No `?=` defaults on make's built-in names | Make defines `AS` (`as`), `CC`, `LD` and others itself, so `?=` never applies. `dev.mk` sets `AS := admin` only when `$(origin AS)` is `default` or `undefined` |
| Tests never drive the stack | `env.mk` refuses `up`, `down`, `restart`, `migrate`, `reset-db` and the other stack goals when `PYTEST_CURRENT_TEST` is set |
| Update the doc in the same change | `docs/architecture/make.md` lists every fragment, target and variable |

A change to a file here makes `make test` (with no `PKG`) run the full `make verify` (`scripts/verify-changed.sh`),
except this guide and `checks.mk`, which run the check list and the docs checks: no suite reads them.
Check a change with `make help`, `make -n <target>` and the fragment's own test where there is one
(`uv run pytest -q scripts/tests/test_make_stack.py` for the stack targets).

## Calling the API as a person (`dev.mk`, `cli.mk`)

Test and call the system through these targets, with `AS=` to act as a person, instead of ad-hoc scripts or SQL; read
the database only to diagnose. Each target signs a seeded person in through the real password sign-in
(`POST /v1/auth/sign-in`) and calls the routes the console calls, with the same `Authorization` and `X-Team-Id`
headers. `api` and `sdk-call` run `scripts/api_as.py`; every other target runs the `opsai` command (`sdk/python`,
`src/ops_ai/_cli/`). Both keep sessions in `.run/api-tokens/` (mode 600) until they expire, one per person, and print
no password. `make help` prints each target's arguments.

| Area | Targets | Example |
|---|---|---|
| Any route | `api`, `sdk-call` | `make api GET /v1/me AS=viewer`; `make sdk-call CALL='ops.raw.platform.me_get()' AS=builder` |
| Chat | `chat`, `chat-script`, `assistant-evals` (REAL=1: the real subset, at most MAX_CALLS model calls), `chat-show`, `chat-calls`, `chat-agents`, `chat-threads`, `chat-kbs`, `chat-connected`, `chat-approve`, `chat-reject`, `chat-submit`, `chat-transcript`, `chat-transcripts` (Markdown to paste) | `make chat AS=james AGENT='Ops Assistant' SAY='What cases are open?'` |
| Knowledge | `kb-bases`, `kb-show`, `kb-documents`, `kb-sources`, `kb-source`, `kb-items`, `kb-add-file`, `kb-add-text`, `kb-sync`, `kb-search`, `kb-changes`, `kb-change` | `make kb-search KB=kb_retail_products TEXT='overdraft fee' AS=james` |
| Apps and connections | `apps-list`, `apps-show`, `apps-add-tool`, `apps-accounts`, `apps-mine`, `apps-connect` (prints the sign-in link), `apps-test`, `apps-auth-configs` | `make apps-connect APP=plugin:opsai.salesforce AS=james` |
| Tools | `tools-list`, `tools-show`, `tools-run` (Mock unless `REAL=1`), `tools-calls`, `tools-call` | `make tools-run APP=plugin:acme.ticketdesk TOOL=ticketdesk_get_ticket INPUT='{"number": 1}' AS=builder` |
| Runs and Human Tasks | `runs-list`, `runs-start` (a test run unless `LIVE=1`), `runs-show`, `runs-events`, `runs-cancel`, `runs-retry`, `tasks-list`, `tasks-show`, `tasks-decide` | `make tasks-decide TASK=wfrun_…:task:1 DECISION=approve AS=approver` |
| Cases, files, documents | `cases-list`, `cases-show`, `cases-note`, `files-list`, `files-show`, `files-upload`, `documents-types`, `documents-type`, `documents-extractions` | `make files-upload FILE=notice.pdf PURPOSE=case_attachment AS=james` |
| People and models | `people-list`, `people-invite` (prints the invite unless `SEND=1`), `people-roles`, `people-me`, `models-aliases`, `models-providers`, `models-keys`, `models-test` (one paid test turn, only with `CONFIRM=1`) | `make people-invite EMAILS=a@bank.example ROLE=viewer AS=admin` |
| Memories | `memories-list`, `memories-forget`, `memories-forget-agent`, `memories-export` | `make memories-forget-agent AGENT='Ops Assistant' AS=james` |
| Test data | `test-data-clean` | `make test-data-clean SINCE=2026-11-07`, then the same with `CONFIRM=1` |

| Variable | Meaning |
|---|---|
| `AS` | A role from `services/platform-service/seed/dev-roles.json` (`admin`, `builder`, `approver`, `viewer`, `security`, `platform`), a seeded person's full name, first name or email name from `people.json` (`james`, `priya`, `maya`, `ravi`, `nadia`, `sam`, `wanjiru`, `aisha`, ...), `<org>/<role>` (the person holding the role in that organisation's home team: `north/admin`, `meridian/viewer`; organisations `harbor`, `north`, `meridian`, `atlas` in `people.json`), or an email. Two matches are refused with both named. Default `admin` |
| `TEAM`, `JSON` | The team to act in (default: the person's own team; a roster person in two teams acts in the organisation's home team for `<org>/<role>`, else their first team in `people.json`). A local stack seeds everyone as Admin in every team unless `OPS_SEED_EVERYONE_ADMIN=false`, so `AS=north/viewer` proves a refusal only with that set; `JSON=1` prints the answer as JSON (`opsai` targets) |
| `SVC`, `Q`, `BODY` (`api` only) | The service (default: the one whose `openapi.json` holds the path; name it for `/v1/chat/*`, which no document holds), the query string (`Q='pageSize=5'`, since make reads any word holding `=` as a variable) and a JSON body |
| `AGENT`, `THREAD`, `TEST`, `KB`, `CONNECTED` (`chat`) | The agent by id, slug or name (default: the team's default agent); an existing thread; `TEST=1` uses the agent page's Test panel, whose thread nothing remembers and the chat list leaves out; a knowledge base; `CONNECTED=<app>` sends the follow-up a Connect card sends once the person has signed in |
| `ENV=staging` (`api`, `sdk-call`) | Calls the staging app named by `STG_APP`; `AS=admin` is the first admin; `team-admin`, `builder`, `approver`, `viewer` and `chat_user` are the role accounts in `~/.config/ops-ai/staging-roles.env`; any roster person or `<org>/<role>` signs in with their `STG_PERSON_*` lines there (with `STG_ROSTER=1` in that file, `make seed-roles ENV=staging` makes a missing one; [docs/deploy/fly-staging.md](../docs/deploy/fly-staging.md)) |

A chat script is YAML or JSON: `agent`, `test`, `kb` and `turns`, each turn `say: …` or `connected: true` with an
`expect` holding any of `tool` (a tool name called), `noTool`, `card` (true or false), `says` (texts the reply holds)
and `credential` (`team` or `person`). Scripts live in `docs/usecases/chat/` as `.yaml`, the one data format
`check-docs.mjs` accepts there. Each chat turn reaches whatever model the stack's aliases point at
(`make demo-model`), so it may be a real model call; a chat that tests a check belongs on a test thread (`TEST=1`), or
the person's memory learns the check as a preference.

### Test data

A dev seed sign-in (`AS=`, `opsai --as`) is a test run, and what it makes carries the prefix `[test] ` in a field the
routes already store: a chat's title, an uploaded file's name, a knowledge page's title (`OPS_TEST_DATA=1` marks a
profile's runs the same way). `make test-data-clean` lists the marked conversations and files of every seeded person,
or of `AS=` alone, grouped by kind, and removes nothing until `CONFIRM=1`; then it deletes each through the console's
own delete route, signed in as its owner. It never touches anything unmarked or owned by someone else. Case notes,
run records and knowledge pages have no delete route, so they stay. Code: `sdk/python/src/ops_ai/_cli/testdata.py`.

## Other fragments in daily use

| Fragment | Targets |
|---|---|
| `dev.mk` | `up`, `down`, `restart`, `health`, `logs`, `ports`, `sample-team`, `sample-teams` (the first teams: Wealth, Lending, Risk), `templates-load` (written templates from files, AS=, TEAM=, FILES=), `demo`, `demo-walk`, `court-order-demo` (MODE=, ENV=staging, SETUP_ONLY=1), `demo-model`, `demo-salesforce*`, `fake-apps`, `runner-wasm`, `reset-db` |
| `checks.mk` | `checks` (the one list of checks; `STAGED=1` for those a staged path can change), `checks-list`; a check is a name in `CHECKS` with its `check-run.<name>` command and `check-paths.<name>` pattern |
| `python.mk` | `test` (T= honoured by every service; PAR= workers for a suite on `PAR_SUITES`, at most `PAR_MAX`, default 4), `test-impacted` (BASE=, PLAN=1; several picked files of a listed suite run on workers; every run ends with `N of M test files not run` unless it ran them all), `agent-guard`, `python-install`, `python-verify`, `sbom` |
| `git.mk` | `commit`, `commit-hunks`, `my-hunks`, `whats-mine`, `unstage`, `git-rules`, `review`, `review-dry-run` (a read-only `make -n` in a `git archive` export; `scripts/in_export_only.py` refuses any checkout) ([Commits](../CLAUDE.md#commits)) |
| `usecase.mk` | `usecase-test`, `usecase-report`, `usecase-list`, `usecase-show`, `usecase-coverage`, `usecase-new`, `usecase-reset`, `usecase-runner-test` |
| `sdk.mk`, `docs.mk` | `openapi`, `sdk`, `sdk-verify`, `sdk-check`; `docs-verify`, `docs-guides-check` |
| `db.mk`, `db-scripts.mk` | `db-up`, `db-down` (both skip under `OPS_INFRA=external` or `shared`), `db-shell`, `db-sweep`, `migrate`, `migration`; the DBA scripts ([deploy/CLAUDE.md](../deploy/CLAUDE.md)); `mssql-remote-*`, the shared SQL Server on Fly for tests from a Mac |
| `usecase.mk` adds `usecase-pick` and `quarantine` | Which use cases CI runs for a diff; the flaky list |
| `pr.mk` (pull request and merge queue checks: [make.md](../docs/architecture/make.md)), `release.mk` (`release-start`, `hotfix-start`, `release-rc`, `release-doctor`: [docs/deploy/release.md](../docs/deploy/release.md)), `staging.mk`, `deps.mk`, `setup.mk`, `experiments.mk`, `videos.mk` (`video-*`: [docs/guide/demo-videos.md](../docs/guide/demo-videos.md); calls the running stack, never starts, stops or resets it) | Releases, staging, dependency locks and mirrors, machine setup, agents-service experiments, demo videos |
| `services.mk` | The generated `<verb>-<svc>` pass-throughs, for example `test-tools` runs `make -C services/tools-service test` |

## Known traps

- A walk target's default of `admin,member` written as `$(or $(AS),admin,member)` => make splits it at the comma and dev.mk already sets `AS := admin`, so only the admin was walked at one width; use `$(comma)` and `WALK_AS` (make/agents.mk)
- `make health` on a resumed box printed the worker DOWN while it ran => a sprite's process elapsed time leaves out the time it slept, so `alive()` in `scripts/stack.sh` reads no clock: a pid counts while it runs the service's command from this checkout (`scripts/tests/test_stack_alive.py`)
- `OPS_INFRA=shared` with the default stack down => The postgres and OPA ports are the default stack's; an offset stack finds nothing there. Run `make up` on the default stack first. Offset 0 with `shared` is refused
- A real-model turn on a worktree's stack answers provider_key_missing => the worktree has no `.env`; `make/env.mk` reads `OPENAI_API_KEY` from the main checkout's `.env`, so put the key there (or in the caller's environment)
- `next dev` started from a Claude session => Next 16.4 exits on a security-upgrade nudge when `AI_AGENT`, `CLAUDECODE` or `CLAUDE_CODE_ENTRYPOINT` is set; `scripts/stack.sh` unsets all three for the console and embed
- `make -n` on a recipe line holding `$(MAKE)` => Make runs the whole line even on a dry run, so its other commands run too; so a marker written after a sub-make goes on a recipe line of its own with no `$(MAKE)`, which `-n` skips (`sample-install` in `make/dev.mk`)
- A use case's fake bank is unreachable on a box ("api.bank.test could not be reached") => a sprite's own private address does not loop back; `scripts/box-standin-address.sh` adds `10.254.0.1` on `lo` as the source of the route `private_address()` reads, on every `box-up` and every `box-usecases` run (a checkpoint restore can drop it)
- `make up` on a box stopped at "has no provider connection openai-local" => the box's models database had lost the connection its aliases were bound to; `demo_model.py MODEL=fake` now makes it again on the fake and moves an alias left on a deleted connection (`scripts/tests/test_demo_model.py`)
- A name kept literal by `override X := $(value X)` (MSG, FILES, FILE, PR, TITLE, BODY_FILE, BASE, DRY, HOURS in `make/git.mk` and `make/gateway.mk`) pasted as `$(X)` into any recipe => the caller's `$(cmd)` or backtick reaches sh and runs; read it from the shell as `"$$X"` (defaults as `"$${X:-default}"`), never pasted (`scripts/tests/test_make_stack.py`)
- A single quote inside a `check-run.<name>` command in `make/checks.mk` => `checks-list` prints it through `printf '%s'`, so the shell eats the quotes and `scripts/tests/test_checks_list.py` no longer finds the command in `make -n checks`, and `checks` runs it inside `bash -c '...'`, which the quote ends early; quote with `"` (the `risk-lab` deselect)
- A fresh worktree's console => `pnpm install` (with scripts) must run once, or `@chanl-ai/ops-ai` is unbuilt and the console answers 500
- A `;` after the `fi` of an `if` that follows `git fetch … &&` in `REVIEW_FOLLOW` (`make/preview.mk`) => the `&&` chain ends there, so a failed fetch still checked out a stale `origin/<branch>`, restarted :3016 and exited 0; keep `&&` through the last step and prove a change with a fetch from a missing remote

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [delivery, deploy and upgrade](../docs/architecture/standards/delivery.md) (`DL1` to `DL9`), [tests](../docs/architecture/standards/testing.md) (`TS1` to `TS8`). The index of every rule is
[engineering standards](../docs/architecture/engineering-standards.md); a review cites the rule id.
