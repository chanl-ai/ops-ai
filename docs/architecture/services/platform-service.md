# platform-service: owner, contracts, invariants, traps

Status: current, written 2026-12-04 from the code and docs cited on each line. Working rules:
[services/platform-service/CLAUDE.md](../../../services/platform-service/CLAUDE.md).

## Owner

| What | Source |
|---|---|
| The identity issuer: tenants, teams, users, members, roles, sessions, invites, API keys, sign-in settings and the audit log; the only service that mints identity tokens | `services/platform-service/CLAUDE.md:5-8`; `docs/architecture/service-map.md:19` |
| One process, two apps: public on :8710 (`create_public_app`, `api/app.py:289`) and internal on :8711 (`create_internal_app`, `api/app.py:1940`) | `services/platform-service/CLAUDE.md:10-11` and the code (the guide cites `:195` and `:1209`, which are stale) |

## Contracts

| Contract | Fact | Source |
|---|---|---|
| Keys | Every other service verifies callers locally against `GET /.well-known/jwks.json` through `packages/ops_identity` | `services/platform-service/CLAUDE.md:8-9`; `docs/architecture/service-map.md:65` |
| Internal app | Answers service tokens only: API-key introspection `/v1/auth/introspect`, acting-for tokens, the permission version | `services/platform-service/CLAUDE.md:12-14` |
| Audit in | `POST /v1/audit-events` on the internal port, from the other services' outbox relays | `docs/architecture/service-map.md:53` |
| Usage out | Calls agents-service `GET /v1/teams/usage` before a team is deleted; no answer refuses the delete | `docs/architecture/service-map.md:64` |
| Policies read live | `settings:view` by documents-service and tools-service | `docs/architecture/service-map.md:50,61` |

## Invariants that must hold

| Invariant | Source |
|---|---|
| No other service mints a platform, refresh, step-up or acting-for token | `services/platform-service/CLAUDE.md:62` |
| Platform tokens live 15 minutes, service tokens 60 seconds, step-up 5 minutes; a reused refresh token ends the session | `CLAUDE.md:63` |
| API key secrets are shown once and stored as SHA-256; sign-in secrets are sealed | `CLAUDE.md:64` |
| `:8711` stays private; a new internal route goes on the internal app and depends on `CurrentService` | `CLAUDE.md:65` |
| Every change to identity, roles, keys and sign-in settings writes an audit row, and a test asserts it | `CLAUDE.md:66` |

## Known traps

| Trigger | What to do | Source |
|---|---|---|
| A migration that adds a tenant-scoped table | Create its row policy after the table, drop it before on downgrade; `make db-ddl-golden` records it | `CLAUDE.md:71` |
| A new team policy flag | Add its entry to `tests/fixtures/reply-pins.json` | `CLAUDE.md:72` |
| A migration that updates policed tables after policies are forced | It sees no rows; read the cells back in the migration test | `CLAUDE.md:73` |
| A new `GET` route such as a lookup list | Add its `budgets.toml` row | `CLAUDE.md:74` |
| A route that decides the members list's admins | One read; per-member reads break the statement budget | `CLAUDE.md:75` |

`CLAUDE.md` above is `services/platform-service/CLAUDE.md`.
