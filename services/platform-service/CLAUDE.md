# platform-service: working rules

Status: current.

The platform service (`ops_platform`) is the identity issuer. It owns tenants, teams, users, members, roles and
custom roles, sessions, invites, API keys, sign-in settings (password, OIDC, SAML, domain proof) and the audit log,
and it is the only service that mints identity tokens. It routes no other service's traffic, apart from `/v1/jobs`,
which joins the background jobs other services own: every other service verifies callers locally with `packages/ops_identity` against this service's published key set
(`GET /.well-known/jwks.json`).

One process serves two apps (`src/ops_platform/__main__.py`): the public app on :8710 (`create_public_app`,
`api/app.py:289`) and the internal app on :8711 (`create_internal_app`, `api/app.py:1940`), which is never published
and answers only service tokens: API-key introspection (`/v1/auth/introspect`), acting-for tokens and the permission
version. Shared service rules: [services/CLAUDE.md](../CLAUDE.md). Cross-folder rules:
[root guide](../../CLAUDE.md#folder-guides).

## Code

| Path | Holds |
|---|---|
| `src/ops_platform/api/app.py`, `api/schemas.py` | Both apps' routes and their models |
| `src/ops_platform/auth.py`, `passwords.py`, `sso.py`, `signin_*.py` | Sign-in, step-up, lockout; protocols from `packages/ops_signin` |
| `src/ops_platform/keys.py`, `api_keys.py`, `acting_for.py` | Token signing (Ed25519), API keys, acting-for tokens |
| `src/ops_platform/roles.py`, `policies.py`, `access_check.py` | Roles grid, team policies, the "why can I" answer |
| `src/ops_platform/teams.py`, `tenants.py`, `team_admin.py`, `workspace_lifecycle.py` | Teams and workspaces |
| `src/ops_platform/jobs.py`, `api/jobs_routes.py` | The Jobs routes: the jobs of each service in `OPS_JOBS_OWNERS` as one list, their counts, and one job, retry and cancel sent to its owner as the person (`as_person.py`) |
| `src/ops_platform/bootstrap.py`, `seed.py` | The first admin (`scripts/dev_admin.py` calls it during `make up`) and the dev seed |
| `src/ops_platform/store/` | All database code; `store/tenancy.py:27` names the tenant role `ops_platform_tenant` |
| `seed/people.json`, `seed/dev-roles.json` | The seeded people and the role → person map that `make api AS=<role>` signs in as |
| `migrations/` | Its own chain, version table `alembic_version_platform`; row security in the chain |
| `tests/` | Sign-in, sessions, roles, members, API keys, audit, RLS (`test_rls.py`), SAML security, migrations |

## Run, test, lint

From this folder (`make help` lists every target):

| Task | Command |
|---|---|
| Serve in the foreground on :8710 and :8711 | `make stop`, then `make run` (in dev it seeds `team_ops` and signs with the dev key) |
| Its tests | `make test`, or from the root `make test PKG=services/platform-service` |
| One test file | `PYTEST_ADDOPTS=tests/test_auth.py make test`: this Makefile ignores `T=` |
| Lint, types, OpenAPI | `make lint`, `make typecheck`, `make openapi-check` |
| Regenerate `openapi.json` | `uv run python scripts/check_openapi.py --write`, or `make openapi` at the root (this Makefile has no `openapi` target) |
| Apply the chain | `make migrate` |
| Background process | `make logs FOLLOW=0`, `make health` |

## Try it as a person

```bash
make api GET /v1/me AS=viewer SVC=platform
make api GET /v1/me/permissions AS=viewer SVC=platform
make api GET /v1/audit AS=admin SVC=platform Q='pageSize=5'
make sdk-call CALL='ops.raw.platform.me_get()' AS=builder
```

`make api` signs in through `POST /v1/auth/sign-in` with the dev password, so these calls exercise this service's
real sign-in path. Reference: [make/CLAUDE.md](../../make/CLAUDE.md).

## Rules for this service

| Rule | Detail |
|---|---|
| One issuer | No other service mints a platform, refresh, step-up or acting-for token; they verify |
| Short tokens | Platform tokens live 15 minutes, service tokens 60 seconds, step-up tokens 5 minutes; refresh tokens rotate; the previous console one still renews until `OPS_PLATFORM_REFRESH_GRACE_SECONDS` after its rotation, and the previous one reused past that ends the session; a secret that matches nothing fails only its own request |
| Secrets at rest | API key secrets are shown once and stored as SHA-256; sign-in secrets are sealed |
| Internal port | `:8711` stays on localhost or the private network; a new internal route goes on the internal app and depends on `CurrentService` |
| Audit | Every change to identity, roles, keys and sign-in settings writes an audit row; tests assert it |
| People in tests | Use the seeded roles (`seed/dev-roles.json`); never a real address |

## Known traps

- A migration that adds a tenant-scoped table, updates policed tables or gets a long revision id => create its row policy after the table and drop it before the table on downgrade; the policy names the table, so neither order works the other way round, and `make db-ddl-golden` (reviewed) records it; a migration that updates `tenants` or other policed tables after policies are forced sees no rows, so read the cells back in the migration test; keep a revision id within 32 characters (`YYYYMMDD_HHMM_<short name>`), because `alembic_version_platform.version_num` is `varchar(32)` and the version update fails after the DDL ran
- A create that makes something in another service, then its row, and deletes that thing when the row fails => read the row at the id again before the delete; an overlapping create of the same id may have saved it and owns the thing
- A route gate moved from a dependency into the route body => path validation now answers first (400 where 404 was); keep the flag check as a dependency after sign-in
- A new team policy flag => add its entry to `tests/fixtures/reply-pins.json`, or this service's verify fails
- A new `GET` route such as a lookup list, or a route that decides the members list's admins => add its `budgets.toml` row, share the request transaction in its session check, and read in one query; per-member reads break the statement budget
- A store change (tables, repositories, migrations, queries) pushed after `make ci-local` alone => ci-local lists `store-mssql` as skipped, so run `deploy/database/mssql_remote.sh test services/platform-service -q <tests>` before the push
- A test that flips `OPS_FLAGS` or `OPS_RISK_SOURCE` after the `signin` rig is built => the app read its settings at build, so set them in a fixture listed before `signin`
- A Risk route that passes `calls()` into its use case => a sample install has no `OPS_KB_URL` to build the client from and answers 500; pass `calls` itself and build the client after the sample check
- A refresh path that revokes a session when a secret fails to match, or a grace renewal that leaves the spent token as the previous one => a colleague who has seen a session id signs its owner out, or a thief's retry leaves the owner's token matching nothing; `IdentityStore.rotate` revokes only on the session's own previous hash after the window, makes the hash a grace renewal replaces the previous one, and returns `Rotation.REFUSED` otherwise, counted and audited by `Auth.renewal_refused`
- A test that moves time for a session => advance the `platform.clock` fixture (`SteppedClock`), never sleep; only `auth.py` reads that clock, so a token minted after an advance verifies in `auth.py` and may be refused where a route verifies it on its own
- A test run in a second worktree through another tree's `.venv` => the editable install imports that tree's sources, so a pass proves nothing here; put this tree's `packages/*/src` and `services/*/src` first on `PYTHONPATH` and print `ops_platform.__file__` before trusting a result
- A test that expects an unhandled error from a route to raise => the kit's middleware answers 500 instead; assert the status and what was cleaned up
- A migration test that deletes the workspace it made => the upgrade writes each workspace an audit entry, which is never deleted, so the delete fails; leave the workspace and free only an id another test needs, and run the file alone, since CI's split decides which tests ran before it

## Reference docs

| Doc | Covers |
|---|---|
| [docs/services/platform-service/overview.md](../../docs/services/platform-service/overview.md) | Credentials, routes, sign-in providers, operations |
| [docs/architecture/identity-and-tenancy.md](../../docs/architecture/identity-and-tenancy.md) | Trust rules every service follows |
| [docs/architecture/roles-and-permissions.md](../../docs/architecture/roles-and-permissions.md) | The roles grid behind `can()` |
| [docs/usecases/platform-service/](../../docs/usecases/README.md) | 22 use cases (sign-in, members and roles, audit, boundary) |
| [openapi.json](openapi.json) | Both apps' operations |

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [layers and ownership](../../docs/architecture/standards/layers.md) (`LY1` to `LY10`), [API contracts and models](../../docs/architecture/standards/api-and-models.md) (`AP1` to `AP7`, `MD1` to `MD4`), [data access](../../docs/architecture/standards/data-access.md) (`DA1` to `DA13`), [tenant isolation and access](../../docs/architecture/standards/tenancy-and-access.md) (`TN1` to `TN5`, `AC1` to `AC5`), [errors, logging and observability](../../docs/architecture/standards/observability.md) (`OB1` to `OB6`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
