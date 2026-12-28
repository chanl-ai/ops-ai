# Staging on one Fly machine

Status: current. A staging copy can run from one image on one Fly app, `<your-app>`, at
https://<your-app>.fly.dev, against a database app `<app-prefix>-db`. Measurements below come from one deploy by `make stg-deploy`: every process up and the click walk 41 of 41 OK, the first row of each list opened. The fourteen per-service apps of `deploy/fly.md` are stopped, not
deleted, and stay the layout production can use. Files: `deploy/fly/`, `deploy/host/`.

## What runs

One machine, shared-cpu-2x with 4 GB, region ewr, volume `ops_ai_data` (1 GB) at `/data`. The process host
(`deploy/host/ops_host.py`) starts the processes of `deploy/fly/processes.toml` in order, waits on each one's ready URL,
restarts one that exits, and stops the machine when one exits more than five times in five minutes.

| Process | Command | Port | Public path |
|---|---|---|---|
| opa | `opa run --server` on tools-service's policy | 8181 | none |
| platform | `python -m ops_platform` | 8710, 8711 internal | `/api/platform/` |
| files | `python -m ops_files`, bytes in `/data/files` | 8750 | `/api/files/` |
| models | `python -m ops_models` | 8730 | `/api/models/v1/` for the settings routes only (provider keys, connections, provider types, aliases), and, while `OPS_GATEWAY_ACCOUNT` is set, the two OpenAI-compatible routes (see [The model gateway](#the-model-gateway)) |
| fake | `python -m fake_openai`: answers from committed rules, calls no provider; for automated runs | 8746 | none |
| tools | `python -m ops_tools` | 8720 | `/api/tools/` |
| kb | `python -m ops_kb`, bytes in `/data/kb-files` | 8740 | `/api/kb/` |
| documents | `python -m ops_documents` | 8760 | `/api/documents/` |
| agents | `python -m ops_agents.api` | 8700 | `/api/agents/` |
| worker | `python -m ops_agents.api.worker` | none | none |
| console | `next start` | 3016 | `/` |
| risklab | `experiments/risk-team/lab/server.py`, the risk team lab behind its own password ([page](../background/risk-team-lab.md)) | 8790 | `/risk-lab` |
| caddy | `caddy run` (`deploy/fly/Caddyfile`), started last | 8080 | the origin |

The bank stand-in stays its own app, `<app-prefix>-bank` (stopped by default): workflows call it as an outside system at its
public URL. Start it with `fly machine start` before a court order run.

## Logins and keys

The machine holds every value the per-service apps held, staged by
`uv run python deploy/fly/staging/apps.py one-secrets --db <private-dir>/staging-db-url.txt --admin
<private-dir>/staging-admin.env --logins <private-dir>/staging-logins.env --models <private-dir>/staging-models.env`
(values never printed).

| Secret | Who gets it |
|---|---|
| `OPS_DATABASE_URL` (the attach's superuser) | The release command only; `withhold` in `processes.toml` keeps it from every process |
| `OPS_DATABASE_URL_<SERVICE>` (`ops_<service>_runtime`) | That service as its `OPS_DATABASE_URL`; the worker uses agents' |
| `OPS_SVC_KEY_<SERVICE>` | That service as its signing key |
| `OPS_PLATFORM_SIGNING_KEY`, `OPS_REVIEW_KEY`, `OPS_SESSION_TOKEN_KEY`, `OPS_SECRETS_KEY` | The services `deploy/images/service_keys.py` names |
| `OPS_MODELS_KEY_AGENTS`, `OPS_MODELS_KEY_KB`, `OPS_MODELS_KEY_DOCUMENTS` | agents and the worker, kb (the same value as agents'), documents. models-service stores only a hash of each, in its own database: a rebuilt database loses them and every call answers 401 `invalid_key`; see The model keys |
| `OPS_SERVICE_PUBLIC_KEYS`, `OPS_BOOTSTRAP_*` (password withheld) | Every process; the release command makes the first admin |
| `OPS_RISK_LAB_USER`, `OPS_RISK_LAB_KEY` | risklab only: the lab's own basic-auth user and generated key. Their one source is `staging-risk-lab.env` in the staging config folder (`deploy/fly/staging-risk-lab.env.example`): the Fly secrets are set from it and the smoke reads it. Either unset, Caddy has no `/risk-lab` route and the other processes start as usual |

A process gets only what its `env` table names (`deploy/host/tests/test_ops_host.py`,
`test_a_withheld_secret_reaches_only_the_process_that_names_it`).

## The demo team and the test teams

Staging has one tenant ("Ops AI staging"); platform-service has no route that makes a second one, so the boundary is
the team. A team is the data boundary: another team's records answer 404 on every route.

| Team | Id | What it holds | Who belongs |
|---|---|---|---|
| Harbor & Pine Operations | new after a reset; found by its name | The demo: the seeded bank's agents, handbooks, skills, guardrails, workflows (the dispute intake `northfield_card_dispute_intake`; the court order workflows `harbor_pine_operations_*`, which `make court-order-demo ENV=staging` makes, since `--no-levy` leaves them out of the seed), runs, cases and chats, and the court order story by mailbox | admin@, builder@ and approver@demo.example with their roles, demo@example.com (viewer), the seed's four bank staff, the first admin |
| Security | `team_security` | The workspace Security team: egress, secrets, the bank module and the platform tools; test leftovers from earlier walks | The first admin, approver@example.com, admin@demo.example (admin, for the mailbox and its secret), `walk3-admin@` (admin) and `walk3-builder@` (builder), the roles accounts for team 3, once its id is typed and the seed has run |
| Customer Operations | found by its name; a reset drops it | A test team: the first seed and probe records; its handbooks renamed "(Customer Operations test team)" | The seed's four bank staff, the first admin |

Walks and probes act in a test team and remove what they make where a route allows:

| Walk | Team | Cleanup |
|---|---|---|
| `deploy/fly/smoke.mjs` (run by `make stg-deploy` after the click walk; `make stg-smoke` runs it alone; `SKIP_SMOKE=1` leaves it out) | `OPS_SMOKE_TEAM` (`STG_ROLES_TEAM` in a deploy, as the roles team's admin); default the admin's first team | Deletes its agent, workflow (archived when it has runs), files, chat and approver, also when a request throws, and the approvers and agents named like its own that an earlier failed run left. Its invite changes the workspace's permission version, so every token issued before it is refused once (`permissions_changed`); the walk renews its own session right after and the console renews on the next call |
| `docs/usecases/lib/stg_click_walk.mjs` | The first admin's first team; it only reads | None needed |
| `scripts/team_isolation_probe.py --seed` | The team given as B (use the test team Customer Operations) | Deletes what it seeded; a case has no delete route and stays |

Install or refresh the demo team with the sample team installer (every line FOUND on a second run):

```
OPS_DEMO_MEMBER_PASSWORD=<phone password> OPS_DEMO_TOOL_APPROVER_PASSWORD=<Security approver password> \
uv run python scripts/sample_team.py install --origin https://<your-app>.fly.dev --admin-env <env file> \
  --name "Harbor & Pine Operations" --workflow-prefix northfield_ --no-levy \
  --member admin@demo.example:admin --member builder@demo.example:builder --member approver@demo.example:approver \
  --tool-access <bank-module-id> --tool-access-team team_security \
  --tool-approver approver@example.com
```

The env file names the first admin (`OPS_BOOTSTRAP_ADMIN_*`), `OPS_DEMO_PASSWORD`, `OPS_DEMO_MODEL_ALIAS=fake` and
`OPS_DEMO_LIVE_MODEL_ALIAS=default`, so the agents answer people on the real model once the install ends
(`scripts/sample-team/admin.env.example`). `scripts/check_demo_team.py` proves each login's role in the team and that
a test team's record is absent from it. `--tool-access` grants the team's workflows the Security team's bank module; the platform tools need no grant, since no team owns them.

### Role accounts

Staging runs with `OPS_ENVIRONMENT = "production"` (`deploy/fly/fly.toml`), so platform-service seeds no people and
accepts no shared password: the dev people of `services/platform-service/seed/dev-roles.json` do not exist here and
answer 401. Staging has its own account for each member role (admin, builder, approver, viewer, chat_user) in each of
two roles teams, and an Admin and a Builder in the Security team, kept in `~/.config/ops-ai/staging-roles.env` (template
`deploy/fly/staging-roles.env.example`; the GitHub secret `STAGING_ROLES_ENV` on a runner). Emails and passwords are
never printed.

| Team | Keys | Made by |
|---|---|---|
| Roles team 1, where use cases write | `STG_ROLES_TEAM`, `STG_ROLE_<ROLE>_EMAIL`, `STG_ROLE_<ROLE>_PASSWORD` | The team id is set by hand; the seed invites the accounts (`walk-<role>@`) |
| Roles team 2, for checks across teams | `STG_ROLES_TEAM_2`, `STG_ROLE2_<ROLE>_EMAIL`, `STG_ROLE2_<ROLE>_PASSWORD` | The seed makes the team "Roles team 2" as the first admin (found by name on a later run) and invites its own accounts (`walk2-<role>@`) |
| The Security team (`team_security`), for what only a Security-team member sees | `STG_ROLES_TEAM_3`, `STG_ROLE3_<ROLE>_EMAIL`, `STG_ROLE3_<ROLE>_PASSWORD` for `ADMIN` and `BUILDER` | The team is the workspace's own and the seed never makes it. A person types its id (Settings, Workspace) as `STG_ROLES_TEAM_3`; only then does the seed invite an Admin and a Builder (`walk3-admin@`, `walk3-builder@`), so a routine seed or walk never does. Seed and check fail when the id is not the workspace's Security team, and the seed leaves an address that already holds another role in the team as it is. The Admin is a Security admin (decides module reviews, manages the allowed hosts, reads any team's secrets), so the file that holds its password is kept at mode 600 like the rest; no other role has an account there. A database reset clears the typed id with the other team ids (`stg_db_reset.sh`): type the new Security team's id again before the next seed |
| Test organisations: each roster person of `services/platform-service/seed/people.json` in an organisation's teams (North Valley Clinics, Meridian Mutual, Atlas Freight; Harbor & Pine's people sign in as the role accounts above) | `STG_PERSON_<ID>_EMAIL`, `STG_PERSON_<ID>_PASSWORD`, where `<ID>` is the person's id without `usr_`, in capitals (`STG_PERSON_NV_ADMIN_*`) | The seed makes each organisation team as `<organisation> - <team>` (found by name on a later run) and invites the person at their roster address with their roster role. Only with the typed line `STG_ROSTER=1` in the file, and only `make seed-roles ENV=staging` on a person's machine, makes a person's password; a runner's seed prints `SKIP person` for a person with no lines, and the check signs in as each person who has them |

A use case acts as a team-2 account with `client(service, role, team=2)` and reads the team's id with `target_team(2)`
(`docs/usecases/lib/usecase_harness.py`); on a local stack the dev seed's Security team stands in for team 2. The sweep
after a page or ui run deletes the run's prefix in each roles team the file names and nowhere else. A file with no
`STG_ROLES_TEAM_2` or `STG_ROLES_TEAM_3` (a runner's older secret) skips that team with a `SKIP team 2` or `SKIP team 3`
line instead of failing the deploy.

| To | Do |
|---|---|
| Make the accounts the install lacks and sign in as each | `make seed-roles ENV=staging` (safe to run again; `make stg-deploy` runs the same seed and check after the signed-in request, and fails the deploy on any FAIL line) |
| Only check, changing nothing | `make roles-check ENV=staging` |
| Call the API as a role | `make api GET /v1/me ENV=staging AS=builder` (`team-admin`, `builder`, `approver`, `viewer`, `chat_user`; `admin` stays the first admin); `AS=north/admin` or `AS=aisha` signs in as that roster person from their `STG_PERSON_*` lines, and one with no lines is refused naming the seed before any request |
| Walk the console as roles | `make agent-ui-walk ORIGIN=https://<your-app>.fly.dev AS=admin,builder,viewer,chat_user ROUTES=/agents [ROLES_ENV=<file>]` (runs the seed first; `member` names the viewer; prints only failing pages and `walk: N pages, M failed`, `VERBOSE=1` for every page) |
| Change an account's password | Reset it in the console, put the new one in the file, then update the `STAGING_ROLES_ENV` secret with the file's contents |

A deploy never invents an account: a role with no lines in the file fails the deploy before the walk, naming
`make seed-roles ENV=staging`, which on a person's machine makes the address and password and appends them. After that,
copy the file into the `STAGING_ROLES_ENV` secret. The same targets with no `ENV` check a local or preview stack, whose
people platform-service seeds at boot; `make up` runs it.

The Security team's accounts need the owner's yes before anyone types `STG_ROLES_TEAM_3`, because the Admin is a
standing Security-admin login on staging. Once the id is typed, the file and the `STAGING_ROLES_ENV` secret must carry
all four team-3 lines (`STG_ROLE3_ADMIN_*` and `STG_ROLE3_BUILDER_*`, email and password), or the deploy's seed fails at
the role accounts step. Keep the generated `walk3-` addresses: the seed re-sends a pending invitation of the same role
and sets the file's password on it, so a real person's address in those lines would take the file's password. To rotate
the Admin's password, use the password row above. To retire the team-3 accounts, remove both members in the console, delete
`STG_ROLES_TEAM_3` and all four `STG_ROLE3_*` lines from the file together, and update the secret. The Admin cannot go
alone: while the id is typed, the seed and the check ask for both accounts, so an id with the Admin's lines gone fails
the deploy at `FAIL role admin (team 3)`. With no id, the deploy skips team 3 with a `SKIP team 3` line.

Records with no delete route stay in the test teams (cases, chats, runs, reviews, document types).

## Deploy

App names are not in the repo. `make stg-deploy`, `stg-rollback` and `stg-health` read them from
`~/.config/ops-ai/staging.env` (or `$OPS_STAGING_CONFIG/staging.env`); copy `deploy/fly/staging.env.example` there and
fill in `STG_APP`, `STG_DB_APP` and `STG_APP_PREFIX`. A missing file stops the command with a message naming the example.
The deploy refuses any app whose name does not start with `STG_APP_PREFIX` (default `<your-app>`). The `.toml` files
carry `<your-app>` or `<app-prefix>` placeholders; the deploy fills them in and passes `-a`.

```
make stg-deploy-ci REF=develop   # on GitHub (deploy-staging.yml), the usual way
make stg-deploy              # from this machine; REF=<sha> deploys another commit; SKIP_BUILD=1 reuses the pushed image
make stg-health              # every process, up or down
make stg-model-keys          # new model keys after models-service's database was rebuilt; changes the live app, so the owner runs it
make stg-smoke               # the smoke check alone against staging, no deploy; writes to staging, so the owner runs it
```

Any change to the process list or the Caddyfile is booted locally before `make stg-deploy`: build the staging image
(`docker build -f deploy/fly/Dockerfile -t ops-stg:local .`), start it with `docker run`, and confirm `/api/platform/v1/health`
and the new route both answer 200. A config Caddy refuses stops the proxy, and every route with it, once the machine is
replaced. `deploy/fly/check_caddyfile.sh` validates the Caddyfile with the image's Caddy; `make checks` (CI's checks
job) and `stg_deploy.sh` run it, and the deploy refuses to build when it fails. It catches a refused Caddyfile, not a
process that will not start, so the local boot is still needed.

Two Caddyfile rules, both from a change that went wrong. A `handle` takes one matcher: `handle /a /a/*` (two paths on one
line) makes Caddy refuse the whole file, so name the matcher (`@x path /a /a/*`, then `handle @x`); `check_caddyfile.sh`
plants that line and sees it refused. A route only some installs carry goes in its own snippet that `deploy/fly/Caddyfile`
imports through an environment variable whose default matches no file (`OPS_PROXY_LAB_ROUTES` and `deploy/fly/risk-lab.caddy`
are the example), because the `proxy` image (Compose, Kubernetes) copies the same Caddyfile and would otherwise ship the
route. `check_caddyfile.sh --self-test` proves the route is absent while the variable is unset and present when it is set.

`deploy/fly/stg_deploy.sh` deploys from `git archive REF`, so uncommitted files never reach the image, and exits
non-zero on any failure. Before the build it refuses a commit that has a migration which `origin/develop`, `origin/main`
and `origin/release/*` lack (staging has one database; a revision no develop image knows fails every later develop deploy
with "Can't locate revision"); a rollback skips the check, `STG_ALLOW_NEW_MIGRATIONS=1` is the owner's override.
`scripts/tests/test_stg_deploy.py` plants such a migration and sees the refusal.

Also before the build, `deploy/fly/check_staging_env.py` reads the Fly app's secret names (`fly secrets list --json`, the
list the `OPENAI_API_KEY` check already fetches), REF's `fly.toml` `[env]` and the exports `env.sh` makes, and runs them
through `ops_host.load`, the host's own reader. It names every `${NAME}` in `processes.toml` that has no value, so a
missing `OPS_MODELS_KEY_KB` stops the deploy in seconds instead of after the build, when the machine would not start. It
reads names only and never prints a value. The optional `OPS_RISK_LAB_*` pair is not required, because `env.sh` exports
each as empty. A name that sits only in a private `staging-*.env` file does not count: the machine never sees it until
`deploy/fly/staging/apps.py one-secrets` stages it, and the refusal says which unset names wait in those files (names
only) and which are in none. An `env.sh` that fails under the entrypoint's `set -eu` is refused with its own error. The
check runs on the deploy path (the GitHub deploy job and
`make stg-deploy`), which holds the Fly token; a pull request's `checks` job has none, so it runs the check's tests only.

| Step | What it does | Measured on 4d5a9e56 |
|---|---|---|
| Build | The `runtime` target on Fly's remote builder, pushed as `registry.fly.io/<your-app>:<sha>` | 31 s with the builder's cache, 177 s without |
| Deploy | The release command (`deploy/fly/release.sh`) migrates every chain as the superuser and makes the first admin; then the machine is replaced in place | 58 s |
| Grants | `grants.sql` from `make db-ddl` at REF on a throwaway local PostgreSQL 18, applied through `fly proxy` as the superuser | 38 s (49 s pulling the image) |
| Health | Polls `ops_host.py --check` over `fly ssh` until every process is up | 10 s |
| OCR | `deploy/fly/check_ocr.py` on the machine: fails unless Tesseract has English data and documents-service's `/health` does not report OCR missing | not measured |
| Converter locked down | `deploy/fly/check_converter_lockdown.py` on the machine, read only (also run by `make stg-health`): fails unless the live converter process runs as uid 10001 with no supplementary groups, holds no environment name its entry in `processes.toml` does not set, and, as its own uid and gid, cannot list `/data` or `/tmp/risk-lab`. It prints names and numbers, never an environment value. Network out is not tested: Fly cannot close it for one process | not measured |
| Plugins | `deploy/images/bake_plugins.py --check` against the app's `OPS_PLUGINS_DIR`: fails unless the plugins match `deploy/plugins.json` by id and version | not measured |
| Model keys | `deploy/fly/stg_model_keys.sh check` runs `deploy/fly/check_model_keys.py` on the machine: one chat call per `OPS_MODELS_KEY_*` secret with no account named, which models-service refuses with 401 `invalid_key` for a key it does not know and with 400 `tenant_required` for one it does, before any model is called, so it spends nothing. A failure names the secret and `make stg-model-keys`. `STG_SKIP_MODEL_KEY_CHECK=1` (exactly) leaves the step out; only `stg-db-reset` sets it, for its own deploy, and issues the keys itself | not measured |
| Signed in | The first admin signs in through the origin and lists agents: platform issues the session, agents-service verifies it | not measured |
| Role accounts | `deploy/fly/role_accounts.py seed`: invites the member-role accounts the install lacks, then signs in as each and checks the role it holds | 4 of 5 signed in on the first read-only check; the chat user is made by the first deploy |
| Walk | `docs/usecases/lib/stg_click_walk.mjs` with the first admin from `<private-dir>/staging-admin.env`; `SKIP_WALK=1` leaves out the walk and the smoke check after it | 136 s, 41 OK |
| Smoke check | `deploy/fly/smoke.mjs` as the roles team's admin (`STG_ROLE_ADMIN_*` in `staging-roles.env`) in `STG_ROLES_TEAM`: makes, publishes and runs an agent, a workflow, files and a document read, opens three console pages, removes what it made, and ends on one `smoke:` line. It runs on the real model, and only two checks call it (one chat answer, one PDF read, which passes when it ends `done` with a value in each required field); a failed read's line carries its error code; `SKIP_SMOKE=1` leaves out only this step. A failed check fails the deploy, and on GitHub a failure after the machine was replaced rolls the deploy back | 17 s, 13 checks |

The image installs Tesseract with English data (`tesseract-ocr`, `tesseract-ocr-eng`), and `fly.toml` sets
`OPS_KB_OCR` and `OPS_ATTACHMENTS_OCR` to `auto`, so scanned pages in knowledge sources and chat attachments are read by
OCR. A deploy whose image lost Tesseract stops at the OCR step instead of letting every scan fail quietly.

Build to every process up: about 2 minutes 20 seconds; with the walk, 4 minutes 33 seconds. The per-service deploy
took about 21 minutes across 14 apps.

### Deploy on GitHub: deploy-staging.yml

`.github/workflows/deploy-staging.yml` is the way to deploy staging. It runs `make stg-deploy REF=<commit>` on a runner
(through `.github/actions/stg-deploy`), one deploy at a time (concurrency group `staging-deploy`: a run that is waiting
is replaced by a newer one, a running one finishes). A deploy from `develop` starts after a full CI run of it, and
runs finish out of commit order, so a deploy that starts when staging already runs that commit or a later one is skipped
(`scripts/staging_order.py`, read from `fly image show`, the image the machines run); a hand-started run is never skipped for this. It starts two ways:

| Trigger | When | Pin |
|---|---|---|
| A full run of `develop` ([delivery](../architecture/delivery.md)) | `ci.yml` job `staging` calls it once `ci-ok` passed for that commit | Deployed, whatever `rc/*`, `release/*` or `hotfix/*` branches exist on origin. Not deployed, with a notice naming the hold, while a live `STAGING_HOLD` is set; not deployed, with a notice, when staging already runs this commit or a later one |
| A push to `hotfix/*` | The same job | Deployed. A live `STAGING_HOLD` still stops it, whatever the ref |
| A release candidate | `make release-rc` starts the run for the tag `vX.Y.Z-rc.N` | A run started by hand: deploys anyway |
| By hand | `make stg-deploy-ci REF=<branch, tag or commit>` (`SKIP_WALK=1`, `REASON=`), or Actions, deploy-staging, Run workflow | Deploys anyway, even a commit older than the one on staging; the summary says which pin it overrode |

| To | Do |
|---|---|
| Put another commit, tag or branch on staging | `make stg-deploy-ci REF=<ref>`; it starts the run and watches it to the end |
| Keep it there through later merges | Set the repository variable `STAGING_HOLD` to `X.Y.Z: reason` (the release it waits for; ignored once tag `vX.Y.Z` exists); merges are still checked but not deployed |
| Test a release on staging | `make release-rc V=X.Y.Z` tags a develop commit and deploys the tag; a push to `hotfix/*` deploys the hotfix. The next full run of `develop` replaces either; set `STAGING_HOLD` to keep it (`docs/deploy/release.md`) |
| Go back to `develop` | Clear `STAGING_HOLD`; the next full run of `develop` deploys, or `make stg-deploy-ci` now |

`REF` is what is deployed; the workflow file runs from `develop` (`WORKFLOW_REF=` changes that). GitHub offers a
hand-started run only for a workflow that is also on the default branch, `main`, so the button and `make stg-deploy-ci`
work once `deploy-staging.yml` has reached `main` in a release; until then use `make stg-deploy` from a machine. A commit
whose image an earlier release pushed is not built again (`SKIP_BUILD=1`). After the deploy the job checks every
process, OCR, plugins and one signed-in request (the first admin signs in and lists agents), then the click walk and the
smoke check, which `skip_walk` leaves out together. If a step fails after the machine was replaced, the job runs `make stg-rollback TO=<the release
before>` without the walk and fails either way, except when the deploy added a migration file the release before lacks (`deploy/fly/rollback_safe.sh`): the older image refuses to start on a database it has no revision for, so the job leaves the machine as it is and the summary says to run `make stg-health`. `make stg-rollback`, by hand and in the job, then asks the database itself ([Roll back](#roll-back-logs-stop)). A failure before that point leaves staging as it was. The job summary
shows the commit, the trigger, the reason, any pin it overrode, the URL, each step's seconds, the walk's counts, the smoke
check's last line (passed and failed counts, and the step and reason when a request stopped it) and the rollback's result. A release is tagged by `release-finish.yml` when its pull request merges into `main`.

The local pin (`staging-pin` in the config folder, written by `repo.sh snapshot`) still stops `make stg-deploy` on the
owner's machine; the runner has no such file, so it reads `STAGING_HOLD` instead.

The job runs in the GitHub environment `staging` (Settings, Environments) and fails, naming what is missing, while any of
these is unset. The variables are the app names, written into `staging.env` on the runner; the secrets are written to
the files `stg_deploy.sh` reads and never printed:

| Secret or variable | Value |
|---|---|
| `vars.STG_APP` | `<your-app>` |
| `vars.STG_DB_APP` | `<app-prefix>-db` |
| `vars.STG_APP_PREFIX` | Optional: `<app-prefix>`; names must start with it (default `<your-app>`) |
| `FLY_API_TOKEN` | Two deploy tokens joined by a comma: `<your-app>` (build, deploy, ssh, releases) and `<app-prefix>-db` (the grants proxy) |
| `STAGING_DB_URL` | The contents of `<private-dir>/staging-db-url.txt` |
| `STAGING_ADMIN_ENV` | The contents of `<private-dir>/staging-admin.env` |
| `STAGING_ROLES_ENV` | The contents of `<private-dir>/staging-roles.env` (one account per member role) |

The runner installs Chromium (`playwright install --with-deps chromium`) for the click walk.

```
fly tokens create deploy -a <your-app> -n "github ops-ai staging" -x 8760h
fly tokens create deploy -a <app-prefix>-db -n "github ops-ai staging grants" -x 8760h
```

Not yet run on GitHub: the call from `ci.yml` with the environment's secrets, a hand-started run, the comma-joined
token, `fly ssh console` and `fly releases` with a deploy token, the pin check and the rollback are proven on the first
runs after merge.

### Batch tests on staging

After a full run of develop deploys staging, the `staging-batch` job of `ci.yml` decides with `scripts/staging_batch.py` whether a batch is due: 10 commits (`BATCH_COMMITS`) or 2 hours (`BATCH_HOURS`) with at least one commit since the last commit that carries a `batch` status, and none while a `batch` status is pending and under 90 minutes old.
When due, it runs `make usecase-test ENV=staging` (every use case marked safe) against staging and writes the `batch` status on the deployed commit: success, or failure naming the count of failed cases; the click walk and smoke check stay in the deploy.
It is advisory: `ci-ok` does not need it and has finished before it starts, so a red batch never blocks a merge. A deploy skipped by a freeze still ends green, so a batch can then run against the release staging already had. Not yet run on GitHub.

### A throwaway app for a risky change

`make stg-prototype-up NAME=<short> SECRETS_PROJECT=<project>` (with `OPENAI_API_KEY` in the environment and `OPS_SECRETS_CMD` set as for `make env-pull`) tries a change on its own Fly app, `<app-prefix>-proto-<NAME>`, before it reaches staging. It runs `stg_deploy.sh` with `STG_APP` set to that app, so the build, grants, process checks and model-key check are the staging ones, and the app uses staging's database; a branch that adds a migration develop lacks is refused in one line, since the database is shared. The staging files are read with `OPS_SECRETS_CMD` into a mode-700 folder that is removed when the run ends, the secrets go to Fly over stdin, and no value is printed. The app is ended when `up` ends, on success, failure or interrupt, unless `PROTO_KEEP=1` (not `KEEP`, which `make/python.mk` defines for the keep-going wrapper and which would reach the script as that wrapper's command line); every app records an expiry two hours out on its machine, and `make stg-prototype-down EXPIRED=1` destroys those past it. `make stg-prototype-down NAME=<short>` ends one and succeeds when it is already gone. A `fly apps create` that fails ends the app only when the listing then holds it (Fly can make the app and still return an error); an error that says the name is taken means another run made it, and that app is left alone. `DRY=1` prints every step, with values masked, and runs none. The click walk and smoke check are skipped unless `SKIP_WALK=0`. Not yet run against Fly: that flyctl's taken-name error reads `already been taken` or `already exists` (the test stands in for it), that the `[metadata]` expiry reaches the machine (`up` fails and ends the app if it does not), that a new app creates its volume on deploy, and the machine size, which is the staging default.

### Production on GitHub: not built yet

No workflow deploys production. A tag `vX.Y.Z` is made by `release-finish.yml` on the merge of a release or hotfix pull request into `main`; nothing deploys
it. A workflow that read a repository variable could not prove that a person approves each deploy, since the
environment's reviewers and the place the deploy token lives are invisible to it. Before one returns, the owner sets up:

| Item | Setting |
|---|---|
| Environment | A `production` environment (Settings, Environments) with required reviewers, and deployment tags limited to `v[0-9]*` |
| Deploy token | `FLY_API_TOKEN` for the production app as a secret of that environment only, never a repository secret |
| Other values | The production app's names as environment variables, and its database address and first-admin file as environment secrets |
| Token for the tag push | A tag pushed with the repository's own token starts no workflow; a token that does, or a hand-started run with the tag |

The workflow's first job, before the job that names the environment, reads the environment's protection rules through the
API and stops unless required reviewers are set and the tag pattern is `v[0-9]*`. It then checks that the tag is on `main`
and that a staging release ran the same tree. The deploy job is `.github/actions/stg-deploy` aimed at the production
apps, so it runs migrations, grants, the process checks and the click walk as staging does.

## Idle, cold boot and memory

| Measure | Value | How |
|---|---|---|
| Cold boot, host start to Caddy | 28 s; agents up 6 s later | `[host] <name>: ready` lines in `fly logs` |
| Wake from stopped | First request answered 200 after 36 to 40 s; Fly's proxy holds it, no error | `fly machine stop`, then one `fetch` of `/login` timed |
| Peak memory during the walk | 1.54 GB in use of 4 GB | `MemTotal - MemAvailable` sampled each second on the machine |
| Largest processes | agents 278 MB, worker 250, tools 169, console 145, documents 134, files 132, kb 128, platform 116, models 100 MB RSS | `/proc/<pid>/status` after the walk |

`fly.toml` sets `auto_stop_machines = "suspend"` and `min_machines_running = 0`: the machine is suspended when no request
has come for a few minutes, and nothing runs on it while it is suspended: not the worker's timers, and not the loops that
claim queued jobs (readings and extractions).

| While the machine is suspended | What happens |
|---|---|
| A job is queued (a reading or extraction asked for) | It waits, unread, until a request wakes the machine (36 to 40 s) and the claim loop runs again |
| A job is running | Its lease runs out meanwhile and it is claimed again after the wake, continuing from the page it was on; each lost lease counts as a lapse, and a job at 5 lapses fails with "stopped after its worker was lost 5 or more times" |

A background read has no request behind it, so a long one can be suspended mid-way. To keep one machine awake, set
`min_machines_running = 1` in `deploy/fly/fly.toml` and deploy: Fly's proxy then never suspends staging's one machine
and queued jobs are claimed at once. It costs the always-on price in the Cost section below. `fly machine start` alone
does not keep it: the proxy suspends it again once it is idle.

## Cost

Fly's list prices (https://docs.fly.io/about/pricing): 2.19 USD a month per shared vCPU and 6.00 USD per GB of RAM
beyond 256 MB per vCPU. shared-cpu-2x with 4 GB is 25.38 USD a month if it never stops; stopped, only the volume
(0.15 USD per GB) and the root filesystem (0.15 USD per GB) are billed, so staging costs about 3.5 US cents per hour it
runs. The database stays at about 3.70 USD a month. The per-service apps came to about 34 USD a month always on at the
same prices (nine 256 MB and four 512 MB machines). **Unverified** against an invoice.

Of those apps, `<app-prefix>-web` and `<app-prefix>-bank` are public and no longer always on: their generated configs
(`deploy/fly/staging/apps.py`) set `auto_stop_machines = "suspend"` and `min_machines_running = 0`, so an idle one is
suspended and billed like a stopped machine, and Fly's proxy resumes it on the next request. Fly documents a resume of well
under a second; it is not measured here (**unverified**). The bank stand-in keeps its memory (holds, disputes and webhook
inbox) through a suspend and loses it on a restart, a deploy or a resume that falls back to a cold start. The other
per-service apps have no public service, so they stay as before.

## The model

A deploy needs no step for the model while the secrets below exist; two sets of secrets are involved. While public sign-up is off, models-service writes the install's shared default
model at start-up from `[env]` in `deploy/fly/fly.toml`: `OPENAI_API_TYPE` (`openai`), `OPS_PROVIDER_MODEL_ID` (a small
cheap OpenAI chat model; change the name there, no code holds it), `OPS_PROVIDER_KEY_NAME` (`openai`) and `OPS_PRICES`.
The key is the Fly secret `OPENAI_API_KEY` (`fly secrets set OPENAI_API_KEY=... -a <app>`, set by the owner), which
`OPS_PROVIDER_KEY_ENV` names: start-up copies it into the shared scope and a rotated secret takes effect at the next start.
Missing, models-service stops naming `OPENAI_API_KEY`, and `make stg-deploy` refuses before it builds. Embeddings use
OpenAI's `text-embedding-3-small`, priced from the catalog, so knowledge search matches; moving from the fake also moves
the existing embedding alias. Every account with no default of its own calls the shared model. Check it with
`GET /v1/models/providers/shared` as any account admin, or on Settings, Models, Connections.

The fake process still runs on the machine (`processes.toml`, port 8746) for automated runs: use cases and walks bind it
by setting `OPENAI_API_BASE` and `OPS_PROVIDER_MODEL_ID=fake-chat` (and `OPS_PROVIDER_EMBEDDING_MODEL_ID=fake-embed`)
themselves, with no `OPS_PROVIDER_KEY_ENV`; `deploy/fly/connect_model.py --base-url http://127.0.0.1:8746/v1` binds an
account's own `default` to it.

| To | Do |
|---|---|
| Point staging at another provider | Set `OPENAI_API_TYPE` (`openai` or `azure`), `OPENAI_API_BASE`, `OPS_PROVIDER_MODEL_ID` and `OPS_PROVIDER_KEY_NAME` in `[env]`, name the key's secret in `OPS_PROVIDER_KEY_ENV` or save it under that name in the install account (Settings, Models, Connections, Add key) and redeploy |
| Change it without a deploy | The install account's Owner uses Change on the shared card. The next start-up rewrites it only when `[env]` itself changed |
| Use an account's own model | That account's admin connects a provider and makes an alias named `default`; its calls use it instead |

### The model keys

The second set is the internal keys the services present to models-service: the Fly secrets `OPS_MODELS_KEY_AGENTS`
(agents and the worker), `OPS_MODELS_KEY_KB` (kb-service, the same value as agents') and `OPS_MODELS_KEY_DOCUMENTS`
(documents-service). models-service keeps a hash of each key in its own database and nothing re-issues them at
start-up, so a rebuilt models database leaves the secrets set and every call answers 401 `invalid_key`: chat, knowledge
embedding (`kb_embed_failed`) and document reads fail while every process reports up. The deploy's Model keys step finds
this before the smoke check does.

| To | Do |
|---|---|
| Find out | `make stg-deploy` stops at the Model keys step naming the secret; or `fly logs -a <your-app>` shows `invalid_key` |
| Repair | `make stg-model-keys` (`BUDGET=` sets the spending cap of each key issued, default 25): runs `connect_model.py --keys-only` on the machine, which issues a key for each purpose whose secrets models-service does not accept and writes the values to a mode-600 file that the same call reads back and removes (a key that exists but whose secret was lost is rotated; a rotated key keeps its budget and spend, so `BUDGET` does not apply to it). Sets the three secrets from stdin, which restarts the app, rewrites `staging-models.env` so a later `one-secrets` does not restore dead keys, waits for every process and checks each key. No value is printed, and only lines of a known shape from the machine are shown. A run that was told a key was issued but cannot read its secret stops with nothing set; a second run rotates the key again |
| Not use | `connect_model.py` without `--keys-only` also rebinds the provider and adds an alias version, which replaces the shared default model |

### The model gateway

A local stack, or an outside agent built on an OpenAI SDK, can use staging's model through two routes that take a model
key as the API key. A computer that cannot reach api.openai.com can still run the real model this way, and nothing about
the provider's own key leaves staging.

| Route (on `https://<your-app>.fly.dev`) | Does |
|---|---|
| `POST /api/models/v1/models/chat/completions` | OpenAI chat completions, streaming included; `model` is a staging alias name (`default`) |
| `POST /api/models/v1/models/embeddings` | OpenAI embeddings on the alias named in `model` |

No other models-service route is open: keys, call log, admission, budgets and the chat model stay internal, and
`GET /models` does not exist here, so a client cannot list models to check its key. The first call tells.

| Setting | Value | Who changes it |
|---|---|---|
| On or off | `OPS_GATEWAY_ACCOUNT` in `deploy/fly/fly.toml`: the account the calls are charged to (`local` on staging). Empty or removed closes both routes on the next deploy | The owner, in a reviewed change; `env.sh` opens the routes only when it is set, and the shared Caddyfile imports them from `deploy/fly/model-gateway.caddy` only then |
| Account | the same value. The proxy sets `X-Tenant-Id` to it on every call (a caller's own is replaced) and deletes the headers that change what a call may spend or see: `X-Budget-Id`, `X-Run-Spend-Cap`, `X-Replay-Key`, `X-Data-Sensitivity`, `X-Call-Purpose`, `X-Run-Id`, `X-Step-Id`, `X-Thread-Id`, `X-Request-Hash` | The owner. One account is right for staging, which has one; an install with customer accounts needs a key that carries its account first |
| Cap | `CAP=<usd>`, default 5: the key's own spending cap; a call over it answers 429 `key_budget_exhausted` | Whoever makes the key |
| Rate | `RATE=<per minute>`, default 60; over it, 429 `rate_limited` | Whoever makes the key |
| Expiry | `EXPIRES_DAYS`, default 7, at most 90; an expired key answers 403 `key_expired`. Every key has one | Whoever makes the key |

"Whoever makes the key" is the install operator: someone with Fly access to staging. `make model-key-create` and `make model-key-revoke` run `connect_model.py` on the machine over Fly, so a person without that access cannot make, change or revoke a key, and a key holder cannot make another.

To give a client a key, or point this computer's stack at staging's model:

| To | Do |
|---|---|
| Make a key | `make model-key-create ENV=staging NAME=acme-agent CAP=5 RATE=60`. It runs `connect_model.py --keys-only --gateway-key` on the machine (no new minter: the same one `make stg-model-keys` uses), refuses an alias that has no price (a call on it would cost nothing, so the cap would never fill) and a name that is taken, and saves the key only to `~/.config/ops-ai/model-key-staging` (mode 600). It is not printed, not an argument and not a Fly secret, so nothing restarts. A second run refuses while the file exists; `REPLACE=1` overwrites it after the old key is revoked |
| Use it from a local stack | `make demo-model VIA=staging` binds `openai-local` to the gateway with the key from that file (the account's provider key `staging-gateway`, set from the file on every run), points `default` at staging's alias of that name, and does not ask OpenAI anything. `make demo-model MODEL=fake` undoes it. With no key file it stops in one line naming `make model-key-create` |
| Use it from an SDK | base URL `https://<your-app>.fly.dev/api/models/v1/models`, API key the file's content, `model` an alias name. One key per client, so one can end without the others |
| Check staging after a deploy | `make model-gateway-probe ENV=staging`: no key and a wrong key must both answer 401 `invalid_key`, and the admin routes must not answer from models-service. It spends nothing and prints `ok` or `FAIL` per line; a 404 on chat means the gateway is not on |
| End a key | `make model-key-revoke ENV=staging NAME=acme-agent`. models-service has no revoke route, so this rotates the key with no overlap and drops the new secret unseen: the old secret answers 401 at once. The key stays listed with its spend, and its name cannot be used again; delete the local key file if it held it |

A key is bound to its own cap, rate and expiry, not to an account: it is charged to whatever `OPS_GATEWAY_ACCOUNT` names,
so this is for staging's single account. Before any customer install opens the gateway, models-service must read the
account from the key and not from a header the proxy sets.

## Facts that shape it

| Fact | Consequence |
|---|---|
| Fly passes `release_command` to the image's entrypoint as arguments | `deploy/fly/entrypoint.sh` runs given arguments and starts the host only with none; otherwise the 512 MB release machine starts every service, runs out of memory and the deploy times out |
| `fly deploy` returns when the machine starts, before the host has started every process | The deploy command polls `--check` before the walk |
| `NEXT_PUBLIC_*` URLs are baked at build and must be absolute | The image is built for one origin: `[build.args] OPS_PUBLIC_ORIGIN` in `fly.toml` |
| Agents' health answers 503 until a model is bound | agents has a `check` URL, not a `ready` gate, so the console and Caddy start without waiting for it |
| A migration can add a table its runtime login cannot read | Every deploy applies `grants.sql` |

## Roll back, logs, stop

| Task | Command |
|---|---|
| Logs | `fly logs -a <your-app>`; each line starts with `[<process>]` |
| Roll back | `make stg-rollback` (the release before) or `TO=<older sha>`; `make stg-deploy-ci REF=<older sha>` does it on GitHub without a build when that sha's image was pushed. Migrations do not roll back, and a service starts only on a database that records its chain's newest revision. So before the machine is touched `make stg-rollback` reads the recorded revisions through `fly proxy` and refuses, with nothing changed, unless every chain of that commit would start: a database ahead of it or behind it is refused, and so is one that cannot be reached. `DRY=1` prints each chain with what the database records and what the commit needs, then stops. `STG_ROLLBACK_UNCHECKED=1` leaves the check out, only for a database known to be at the commit's revisions, as after `make stg-db-restore` to a snapshot of then, and is refused together with `DRY=1`, which would have nothing to show |
| Stop | `fly machine stop <id> -a <your-app>`; the next request starts it |

## Check a database for a skipped revision

A version table holds only a chain's head, so a revision that was moved to follow others after a database ran it leaves
that database without what those others add, and alembic reports it as up to date. `make up` finds this on a local
database from a record it keeps in a PostgreSQL comment (`scripts/schema_sync.py`); staging has no such record, and
the CI check `migration-parents` only stops new moves. Thirteen revisions were moved before it existed, the last on
2026-12-11. A staging database built from empty after that date ran every revision. One built earlier and not reset
since may have skipped some; models-service is the proven case, where a database migrated before the move lacks
`provider_connections.tenant_id`. Through the proxy the reset uses (`open_db_proxy` in `deploy/fly/stg_db.sh`), this
returns one row on a correct database and none on a skipped one:

```
SELECT column_name FROM information_schema.columns WHERE table_name = 'provider_connections' AND column_name = 'tenant_id';
```

Staging's database is throwaway, so the repair for a skipped chain is `make stg-db-reset CONFIRM=staging`. Alembic will
not run a revision the database is already past, so a deploy alone does not fix it.

## Reset the database and snapshots

Staging's database is throwaway (decided 2026-12-08). A pull request head with new migrations may be deployed with
`STG_ALLOW_NEW_MIGRATIONS=1`; the database then holds revisions no develop image knows, and develop's deploy fails with
"Can't locate revision" until the database is reset.

| To | Run |
|---|---|
| Reset, then put develop back (one command) | `make stg-db-reset CONFIRM=staging` |
| Copy the database now | `make stg-db-snapshot` |
| Undo to a copy | `make stg-db-restore SNAP=<id> CONFIRM=staging` (without `SNAP` it lists the ids) |

`stg-db-reset` refuses unless `STG_APP` and `STG_DB_APP` are exactly the names in `staging.env` (an app named like staging
but not in the file, or one named prod, is refused) and `CONFIRM=staging` is set. It prints the tables it will drop, takes a
snapshot, stops the machines, drops and recreates the `public` schema (every service's tables and version tables, and the
vector extension; staging has one database), then runs `stg_deploy.sh` at `origin/develop`, so the release command migrates
every chain and makes the first admin, `grants.sql` is applied, and the role accounts and click walk run. The roles
teams' ids in `staging-roles.env` belong to the dropped database, so the reset sets them aside
(`staging-roles.env.before-reset`) and the seed makes "Roles team 1" and "Roles team 2" again with the same accounts. The
court order demo is set up again under the same team name; the rest of the demo team (the dispute story, its people) comes
back with the installer above.

The reset then leaves what the next deploy needs, and does so when the deploy or a later step is red, because the schema is
already dropped by then. The exit status is the first failing step's.

| Step | What it does | Why |
|---|---|---|
| Deploy | `stg_deploy.sh` with `SKIP_SMOKE=1` and `STG_SKIP_MODEL_KEY_CHECK=1` (set for this one call; a value other than exactly `1` runs the check, and no other deploy sets it) | The smoke check's chat turn and PDF read call the account's model, and the drop took the saved key. The drop also took the hash of every `OPS_MODELS_KEY_*` key models-service held, so the deploy's Model keys step would stop the deploy before the role seed |
| Issue the model keys | `stg_model_keys.sh` (the work of `make stg-model-keys`: issues keys, sets the three secrets, restarts, waits for every process), then `stg_model_keys.sh check`. A failure of either prints one fixed message and fails the reset | The check the deploy left out, run after the keys exist. Before the provider key is saved and the smoke check runs, which both need a key models-service accepts |
| Save the model key | One `fly ssh console` call runs `deploy/install/install_api.py secret` as the first admin, saving `OPENAI_API_KEY` as the account's provider key | The machine's shell expands the key and the admin password from its own Fly secrets, so neither reaches this computer or a log |
| Smoke check | `stg_smoke.sh`, on its own; skipped when the deploy, the model keys or the key save already failed | It runs after the key exists |
| Set up the court order demo | `mailbox_demo.py setup --env staging`, one line per record: FOUND, MADE, FIXED or FAIL. A FAIL makes the reset red and prints `make court-order-demo ENV=staging SETUP_ONLY=1`, which runs it again; the steps after it still run ([court order demo](../console/mailbox-demo.md)) | The drop took the team, its workflows, bank module and mailbox |
| Replace the secret | `gh secret set STAGING_ROLES_ENV --env staging`, the new `staging-roles.env` on stdin | The CI deploy reads this secret, and it kept the dropped database's team ids, so every role seed answered 403 `team_forbidden`. Skipped, with a message, when the file holds no `STG_ROLES_TEAM` lines (the deploy stopped before the role seed), so the secret never loses its ids |

If `gh` refuses (no login, or no right on the repository's `staging` environment), the reset prints
`gh secret set STAGING_ROLES_ENV --env staging < <your-config>/staging-roles.env`, exits non-zero, and that one command
finishes it. A `team_forbidden` answer while seeding names the team id and the `STG_ROLES_TEAM` key in the file: that id
belongs to another database, so remove its line and run the seed again.

A snapshot is a `pg_dump -Fc` file in `~/.config/ops-ai/staging-snapshots` (mode 600), taken before every reset and before
every deploy with `STG_ALLOW_NEW_MIGRATIONS=1`; the newest 3 are kept (`STG_SNAP_KEEP`). Dumps were chosen over Fly volume
snapshots because a dump restores into the running cluster with one command and runs the same on a local throwaway
Postgres, while a volume snapshot restores only into a new volume, so a new Postgres machine and a new attach URL. They run
in the cluster's major version through docker (`STG_PG_IMAGE`). A restore stops the machines, drops `public`, restores the
dump and starts the machines; it does not deploy, so redeploy the commit whose migrations the snapshot holds if the running
image differs.

Every script reaches the database only through `open_db_proxy` (`deploy/fly/stg_db.sh`), which first calls
`stg_require_staging_db`: the app names must be exactly those in `staging.env`, and a database URL from the environment
(`STG_DB_DIRECT_URL`) is refused with exit 2, and so is any libpq variable that can point `psql` at another server or
account (`PGHOST`, `PGHOSTADDR`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGPASSWORD`, `PGPASSFILE`, `PGSERVICE`,
`PGSERVICEFILE`, `PGSSLMODE`, `PGOPTIONS`), set or empty; unset it and rerun. `stg_deploy.sh` makes the same refusal
before its build. The proxy step fails before anything changes when its port already answers
(another process holds it; set `STG_PROXY_PORT`), when `fly proxy` exits, or when the port never answers in 30 seconds. A
restore refuses a 0-byte snapshot, and a failed drop or `pg_restore` says the machines are stopped and how to start them.
Before a drop, the machines are listed and stopped; a failed list or stop, or a list with no machine ids, ends the run
with exit 1 and nothing dropped. A `staging-pin` file that exists but cannot be read stops `stg-deploy` and `stg-db-reset`
with exit 2, because it may hold an open release PR's commit.

The scripts reach only staging's attach, so `scripts/tests/test_stg_db_reset.py` runs them with `fly`, `psql`, `docker`
and `gh` replaced by stubs: it checks the order of plan, snapshot, stop, drop and deploy, the refusals above, and what the
reset leaves for the next deploy.

## Not covered

| Item | State |
|---|---|
| Files uploaded before the move | Copied once when moving to one machine: `<app-prefix>-files` started, `/data/files/objects` tarred out over `fly ssh`, unpacked into the machine's `/data/files` without overwriting, the old machine stopped again. Before the copy their downloads answered 502 |
| One process for the Python services | Measured before staging moved to one machine |
| Outgoing mail | `OPS_MAIL_PROVIDER=none` |
| The embed app | Not in the image |
| Processes run as root in the container | The per-service images run as uid 10001; this one does not yet |
