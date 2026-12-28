# Deploy: working rules

Status: current.

`deploy/` holds everything that runs Ops AI outside a developer's stack: the images every target starts, the
targets themselves (Compose, Kubernetes, Fly, the one-command install, the release package), the schema as scripts a
DBA applies, and the checks that prove each target installs and walks. It owns no product behaviour: a service's code,
settings and migrations live in `services/` and `packages/`, and `deploy/` only packages and starts them. Folder
overview: [README.md](README.md). Design: [service map, "Deployment targets"](../docs/architecture/service-map.md).

Shared rules (onion order, the one local stack, targeted tests, commit hooks) are in the root guide and are not
repeated here: [onion order](../CLAUDE.md#onion-order), [one local stack](../CLAUDE.md#one-local-stack),
[tests](../CLAUDE.md#tests), [commits](../CLAUDE.md#commits), [folder guides](../CLAUDE.md#folder-guides), and the
make layout in [docs/architecture/make.md](../docs/architecture/make.md).

## What lives here

| Path | Owns | Guide |
|---|---|---|
| `images/` | What every image runs at start: entrypoint, migration order (`chains`), first admin, health check, console start, plugin baking | [images/CLAUDE.md](images/CLAUDE.md) |
| `fly/Dockerfile` | Every image, one build target per service plus `console`, `opa`, `proxy`, `db-scripts`, `test-mssql` and `runtime` (the one-image app) | [fly/README.md](fly/README.md) |
| `compose/` | `app.yaml` (the install as containers) with `build.yaml`, `dba.yaml`, `try.yaml`, `mailbox-demo.yaml` overlays; `compose.yaml` (the dev stack's PostgreSQL, OPA and mail servers) | [compose/README.md](compose/README.md) |
| `k8s/` | Kustomize base written by `generate.py`, overlays `example` and `kind`, per-service Secrets | [k8s/README.md](k8s/README.md) |
| `fly/` | Staging on Fly: the one-machine app (`fly.toml`, `processes.toml`) that `make stg-deploy` drives, and the per-image apps (`staging/apps.py`) | [fly/README.md](fly/README.md) |
| `host/` | `ops_host.py`, the process host that runs the services `OPS_ENABLED_SERVICES` names on one machine | [host/README.md](host/README.md) |
| `database/` | The schema as DBA scripts: baseline, guarded upgrades, drift, roles and grants, the SQL Server golden DDL | [database/README.md](database/README.md) |
| `install/` | `install_api.py`, the steps of `../install.sh` that need Python, run inside an image | [install/README.md](install/README.md) |
| `release/` | The versioned package a client team installs with no checkout, the multi-platform image build | [release/README.md](release/README.md) |
| `devhost/` | A Coder template for a shared dev VM, one workspace per developer from `.devcontainer/` | [devhost/README.md](devhost/README.md) |
| `mirror-test/` | The behind-a-company-mirror lane: a clean install through a local Nexus on a closed network | [mirror-test/CLAUDE.md](mirror-test/CLAUDE.md) |
| `plugins.json` | The plugins every image ships with, each pinned to a full commit and the sha256 digest of its folder; `images/bake_plugins.py` reads it and refuses a download that differs | [docs/guide/plugins.md](../docs/guide/plugins.md) |
| `vm/` | Does not exist yet. The VM target (systemd units, native PostgreSQL, no container runtime) is designed only | [service map](../docs/architecture/service-map.md) |

## How the targets fit together

Every target starts the same images, built from `fly/Dockerfile`, and differs only in how it supplies settings,
secrets and the database.

| Concern | One source | Read by |
|---|---|---|
| Images | `fly/Dockerfile` targets; `release/images.sh` builds them from `git archive` of one commit | `compose/build.yaml`, `k8s/proof.sh`, Fly, `release/package.sh`, `.github/workflows/release-images.yml` |
| Migrations | `images/chains` (agents, tools, models, kb, platform, files, documents) and `images/migrate.sh` | compose's migrate job, Fly's release command (`fly/release.sh`), the k8s migrate Job, `database/schema.py` |
| Settings every service shares | `x-settings` in `compose/app.yaml` | `k8s/generate.py`, which writes them into the base ConfigMap, so the two cannot disagree |
| Keys per service | `images/service_keys.py` (which keys each service uses); `fly/generate_keys.py` makes them | `fly/staging/apps.py`, `k8s/write_secrets.py`, `fly/processes.toml` |
| Database logins | one login per service, owning only its tables (`database/` baseline, grants) | every target; the superuser migrates and no running process holds it |
| Policy | OPA, loaded from `services/tools-service/policy` | a container in compose and k8s, a process on Fly |
| One origin | `fly/Caddyfile`: `/` the console, `/api/<service>/` each browser-facing service | the `proxy` image (compose, k8s, per-image Fly apps) and the `caddy` process on the one-machine app |

Rules that hold for every target:

- A release must run on one virtual machine with no container runtime, on PostgreSQL alone. Nothing here may add a
  dependency that only exists as a container.
- Settings come from `OPS_*` environment values or from files under `/run/secrets` named after the setting
  (`images/entrypoint.sh`); no target writes a `.env` into an image, and no env file is committed.
- A target never hands a service a key or login it does not use; add a key to `images/service_keys.py` first, then
  every target picks it up.
- A new service needs its build target in `fly/Dockerfile`, its chain in `images/chains`, its row in
  `k8s/generate.py` and `fly/staging/apps.py`, its process in `fly/processes.toml`, and its keys in
  `images/service_keys.py`.

## Make targets that act on deploy/

Run from the repo root; `make help` lists them with their arguments.

| Target | Runs | Safe to run locally |
|---|---|---|
| `make db-ddl SERVER=<url>`, `db-upgrade-sql FROM=<ref>`, `db-drift`, `db-release` | `database/schema.py` against a throwaway server you name | Yes, against a throwaway server; never the stack's database |
| `make db-ddl-golden` | Rewrites `database/golden/mssql/` from the store models | Only after reviewing the model change it records |
| `make db-scripts-proof FROM=<ref>` | `database/proof.sh` on its own PostgreSQL container (:15499) | Yes; slow, needs Docker |
| `make release-package TAG=<ref>` | `release/package.sh`: images, bundle, tarball, checksums in `dist/` | Slow; builds every image |
| `make release-proof PACKAGE=…` | `release/proof.sh`: installs a tarball alone and walks it | Slow |
| `make install-proof` | `release/install_proof.sh`: a fresh clone through `./install.sh` on GHCR images | Slow; pulls images |
| `make release-start`, `hotfix-start`, `release-rc` | `scripts/release.py`: the version pull request into `develop`, the `-rc.N` tag on a develop commit with its staging deploy and the pull request from `rc/X.Y.Z` into `main` ([docs/deploy/release.md](../docs/deploy/release.md)) | Push a branch or tag with `DRY=0` |
| `make stg-deploy`, `stg-rollback`, `stg-health` | `fly/stg_deploy.sh` on the app named by `STG_APP` in your staging config | Changes a live Fly app |
| `make stg-prototype-up NAME=`, `stg-prototype-down NAME=` (or `EXPIRED=1`) | `fly/stg_prototype.sh`: a throwaway Fly app `<prefix>-proto-<NAME>` deployed by `stg_deploy.sh`, sharing staging's database; ended on exit unless `PROTO_KEEP=1` (not `KEEP`, which make/python.mk defines); `DRY=1` prints the steps | Creates and destroys a Fly app; refuses a branch with a new migration; the secrets pass through a mode-700 folder removed at exit |
| `make stg-db-reset CONFIRM=staging`, `stg-db-snapshot`, `stg-db-restore SNAP= CONFIRM=staging` | `fly/stg_db_reset.sh`, `stg_db_snapshot.sh`, `stg_db_restore.sh` (shared helpers in `fly/stg_db.sh`) | Drop and rebuild or restore staging's database; refuse any app not named exactly in staging.env; snapshots in `~/.config/ops-ai/staging-snapshots`, newest 3 kept |
| `make court-order-demo ENV=staging` (`SETUP_ONLY=1`, `MODE=mail`) | `fly/staging/mailbox_demo.py`: repairs the court order demo's team, second person, bank module, mailbox and workflows, then walks a notice ([court order demo](../docs/console/mailbox-demo.md)) | Writes to staging in the demo's own team; `stg-db-reset` runs the setup after its deploy |
| `make stg-smoke` | `fly/stg_smoke.sh`: the deploy's smoke check alone, no deploy | Writes to staging (makes and removes records in the roles team); only the owner runs it |
| `make stg-model-keys` | `fly/stg_model_keys.sh`: issues model keys models-service knows, sets the `OPS_MODELS_KEY_*` secrets and restarts | Changes a live Fly app; no value is printed |
| `make model-key-create`, `make model-key-revoke` | `fly/stg_model_keys.sh gateway` and `revoke`: one capped, expiring key for a client of staging's model gateway, saved only to `~/.config/ops-ai/model-key-staging`; revoke rotates it with no overlap (models-service has no revoke route) | Changes live key rows, no secret and no restart; the value is never printed |
| `make model-gateway-probe ENV=staging` | `fly/probe_model_gateway.py`: no-spend check that the gateway answers 401 `invalid_key` to no key and a wrong key and exposes no admin route | Run it after a staging deploy; a 404 on chat means the gateway is off |
| `make stg-deploy-ci REF=` | `fly/stg_deploy_ci.sh`: starts `.github/workflows/deploy-staging.yml` on GitHub and watches it | Changes a live Fly app |
| `make uc-sql-server` | `fly/mssql/run-usecases.sh` on a SQL Server test machine | Starts paid machines |
| `make qa-mirror`, `mirror-down` | `mirror-test/lane.sh` | Yes; its own compose project, slow |

Staging app names come from `$OPS_STAGING_CONFIG/staging.env` (default `~/.config/ops-ai/staging.env`, template
`fly/staging.env.example`); `fly/stg_env.sh` refuses any app outside `STG_APP_PREFIX`. The repository holds no app
name, org or host.

## Tests and proofs

| Check | Command | Where it runs |
|---|---|---|
| DBA script tests (offline SQL renders, SQL Server golden files, runtime logins, isolation markings) | `uv run pytest -q deploy/database/tests` | `make verify` (`pool-deploy` in `make/python.mk`), CI |
| k8s secret writer | `uv run pytest -q deploy/k8s/tests` | `make verify`, CI |
| k8s base is what `generate.py` writes | `uv run python deploy/k8s/generate.py --check` | `make python-verify`, CI |
| Process host | `uv run pytest -q deploy/host/tests` | Nowhere automatically: neither `pool-deploy` nor CI runs it, so run it after changing `host/` |
| Compose install end to end | `sh deploy/compose/proof.sh` (`KEEP=1`, `BUILD=0`) | By hand; project `ops-compose` on :18890 |
| Court order demo by email on the release images | `sh deploy/compose/mailbox_proof.sh` | By hand |
| Kubernetes on kind | `sh deploy/k8s/proof.sh` (`KEEP=1`, `BUILD=0`) | By hand; localhost:18891 |
| DBA scripts | `make db-scripts-proof` | By hand |
| Any install's origin | `OPS_SMOKE_EMAIL=… OPS_SMOKE_PASSWORD=… node deploy/fly/smoke.mjs <origin>` (acts in a test team; use a fake model unless spend is intended) | Every proof above, and after a staging deploy |

The proofs start their own databases and compose projects on their own ports and never touch the dev stack. After a
migration lands, run `uv run pytest -q deploy/database/tests` before committing: the golden files and the offline SQL
check fail on a revision SQL Server cannot render.

Broken on the current checkout: `deploy/database/tests` has 4 failures. The SQL Server golden files for agents and
tools stop at earlier revisions than the chains (`test_mssql_ddl.py`, fixed by `make db-ddl-golden` after review), and
agents revision `0099_review_asker_is_person` does not render as offline SQL (`test_offline.py`).

## Known traps

- A route the console calls but `fly/Caddyfile` does not list falls through to the console and answers 404 on every target that shares the file => models-service routes only its settings paths, so a new console call on it needs its pattern in `@models_settings`. `scripts/check_gateway_routes.py` (in `make checks`) fails the missing route. The OpenAI routes (completions, embeddings) are never listed there: they are in `fly/model-gateway.caddy`, imported only where `OPS_GATEWAY_ACCOUNT` is set, with the account pinned and the spend headers deleted (`fly/tests/test_model_gateway_route.py` runs the real Caddyfile).
- `handle /a /a/*` (two paths on one handle) makes Caddy refuse the whole file, so staging loses every route once the machine is replaced, and a route added to `fly/Caddyfile` for one install also ships in the `proxy` image (compose, k8s), which copies the file => name a matcher (`@x path /a /a/*`, then `handle @x`) and put a one-install route in its own snippet imported through an env var with a no-match default, as `fly/risk-lab.caddy` is; `fly/check_caddyfile.sh` (in `make checks` and before every `stg-deploy` build) refuses the first and its `--self-test` proves the second; detail in [Fly, one machine](../docs/deploy/fly-staging.md).

- A lab or feature branch deployed to the shared staging app ran its new migration there, and every later develop deploy failed with "Can't locate revision" => `fly/stg_deploy.sh` refuses a commit whose migrations are not on origin/develop, main or release/*; test a new migration on its own database, and repair by merging the branch, never by stamping or downgrading. When the owner allowed it (`STG_ALLOW_NEW_MIGRATIONS=1`, which snapshots first), repair with `make stg-db-reset CONFIRM=staging`; staging's database is throwaway.

- A destructive staging script that trusted `stg_env.sh` accepted any app named with the prefix, a `STG_APP` in the environment beat the file, and a database URL from the environment (`STG_DB_DIRECT_URL`) let a reset or restore drop any database, past the app-name guard => destructive scripts call `stg_require_staging_app` (`fly/stg_db.sh`), which accepts only the names in staging.env, and reach the database only through `open_db_proxy`, which calls `stg_require_staging_db` and refuses that variable; never add a second path that sets `superuser`. Separately, `KEEP=1 make stg-prototype-up` ended the app it was told to keep => `make/python.mk` defines `KEEP`, and a recipe gets that file's value in place of the environment's, so the script reads `PROTO_KEEP`; a variable a script reads is never one a file under `make/` sets (`test_stg_prototype.py` starts the make target).

- A machine stop that ended in `|| true`, and an empty `staging-db-url.txt` that psql read as the local default database, both let the schema drop run => a step that guards a destructive one never ends in `|| true`; `stop_machines` fails the run, and `stg_require_staging_db` refuses a URL file that is not one postgres line with a database name.

- `PGHOSTADDR` or `PGSERVICE` in the caller's shell sent psql to a server the URL file does not name, and a machine list that succeeded with no ids let the drop run with nothing stopped => `stg_refuse_pg_env` (`fly/stg_db.sh`) refuses every libpq connection variable, and `stop_machines` refuses an empty list. An unreadable `staging-pin` read as no pin (`cat ... || true`) and let a deploy past an open release PR => `stg_read_pin` is the one reader and stops the run on a pin that exists but cannot be read.

- `make stg-db-reset` deployed develop after the drop and stopped at the deploy's Model keys step, because the drop took every key's hash from models-service, so no role seed ran and the roles secret kept its old ids => `stg_db_reset.sh` sets `STG_SKIP_MODEL_KEY_CHECK=1` for its own deploy call only, then runs `stg_model_keys.sh` and `stg_model_keys.sh check` before the provider key save and the smoke check; a normal deploy never sets it, and only the value `1` skips.

- A failed staging deploy re-run (`gh run rerun`) failed its migrate step with "Can't locate revision" after a later develop deploy had already migrated the shared databases => a re-run deploys the old commit, which cannot downgrade them; start a new deploy of the current develop head (`make stg-deploy-ci REF=develop`) and never re-run an old run.

- Chat, KB embedding and PDF reads answered 401 `invalid_key` after models-service's database was rebuilt, with every process up and the Fly secrets still set => models-service keeps only a hash of each `OPS_MODELS_KEY_*` and nothing re-issues them at start-up; the deploy's Model keys step (`fly/check_model_keys.py`) names the secret, and `make stg-model-keys` repairs it. Never run `connect_model.py` without `--keys-only` for this: it rebinds the provider and adds an alias version. Separately, a missing `OPS_MODELS_KEY_KB` showed only after the 10-minute build, when the host refused to start => `fly/check_staging_env.py` runs before the build and names every `${NAME}` in `processes.toml` that no Fly secret, `fly.toml` `[env]` or `env.sh` default sets; stage the name with `staging/apps.py one-secrets`, and give an optional one an `env.sh` default.

- CodeQL `py/clear-text-logging-sensitive-data` flagged a status line that printed only a key id and a budget => the data flow began at a table named `PURPOSE_SECRETS` (a name with "secret" in it is taken for a value); name a table for what it holds (`PURPOSE_ENV_NAMES`) and read the path in the analysis SARIF before changing a print. `connect_model.py --keys-only` refuses to run without `--secrets-file`, so the values reach only a new mode-600 file the caller reads and never stdout.

- A key secrets file opened with `O_TRUNC` and `chmod`ed after the write kept an existing file's 644 mode while the values went in, and a symlink at the path was followed into its target => `_write_private` unlinks the path and creates it with `O_EXCL | O_NOFOLLOW` at 0o600; never open a secrets path for truncation.

- A model change merged green and the next merge queue group was dropped by `test_mssql_ddl.py` => `ci.yml` job `golden-ddl` runs it on every plan whose `store` key is true, a pull request included; run `make db-ddl-golden`, review the diff and commit it with the model change

## Generated files

| File | Written by | Check |
|---|---|---|
| `k8s/base/**` | `uv run python deploy/k8s/generate.py` | `generate.py --check` |
| `fly/staging/<app>.toml` | `uv run python deploy/fly/staging/apps.py write` | none; regenerate after editing `apps.py` |
| `database/golden/mssql/*.sql` | `make db-ddl-golden` | `database/tests/test_mssql_ddl.py` |
| `dist/` | `release-package`, `db-ddl`, `db-release` | gitignored |

Edit the generator, regenerate, and commit both; never hand-edit a generated file.

## Reference docs

| Topic | Doc |
|---|---|
| Compose install | [docs/deploy/compose.md](../docs/deploy/compose.md) |
| One-command install, upgrade, backup, behind a mirror | [docs/deploy/install.md](../docs/deploy/install.md) |
| Release package and its install guide | [docs/deploy/release-package.md](../docs/deploy/release-package.md), [docs/deploy/package-install.md](../docs/deploy/package-install.md) (the package's INSTALL.md) |
| Kubernetes | [docs/deploy/kubernetes.md](../docs/deploy/kubernetes.md) |
| Fly, one app per image | [docs/deploy/fly.md](../docs/deploy/fly.md) |
| Fly, one machine (what `make stg-deploy` runs) | [docs/deploy/fly-staging.md](../docs/deploy/fly-staging.md) |
| DBA scripts and SQL Server | [docs/deploy/database.md](../docs/deploy/database.md) |
| Shared dev host | [docs/deploy/devhost.md](../docs/deploy/devhost.md) |
| The demo's mail server | [docs/deploy/demo-mailbox.md](../docs/deploy/demo-mailbox.md) |
| Docs site hosting | [docs/deploy/docs-site.md](../docs/deploy/docs-site.md) |

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [delivery, deploy and upgrade](../docs/architecture/standards/delivery.md) (`DL1` to `DL9`), [data access](../docs/architecture/standards/data-access.md) (`DA1` to `DA13`). The index of every rule is
[engineering standards](../docs/architecture/engineering-standards.md); a review cites the rule id.
