# tools-service: owner, contracts, invariants, traps

Status: current. Facts come from the code and docs cited on each line. Working rules:
[services/tools-service/CLAUDE.md](../../../services/tools-service/CLAUDE.md).
`TRAPS.md` below is the file beside that guide.

## Owner

| What | Source |
|---|---|
| The only way a tool call leaves the platform: tool-module registry, apps and accounts, secrets, egress allow-list, mailboxes, plugins, mocks, code-tool runs and the call log; serves the MCP endpoint | `services/tools-service/CLAUDE.md:5-9`; `docs/architecture/service-map.md:21` |
| Every call is decided by OPA in `policy/gateway.rego` | `services/tools-service/CLAUDE.md:7` |
| It does not decide what an agent may hold: agents-service grants, this service checks | `services/tools-service/CLAUDE.md:13-14` |

## Contracts

| Contract | Fact | Source |
|---|---|---|
| In from agents-service | A tool call with an approval token per call; a write's policy at `GET /v1/tools/{name}` | `docs/architecture/service-map.md:57-58` |
| Out to runner-service | Code tools run at `OPS_RUNNER_URL`, `POST /v1/runs` with a service token; tools-service is its only caller | `services/runner-service/CLAUDE.md:12` |
| Out to models-service | The check before sending, with its own model key, never a provider credential | `services/tools-service/CLAUDE.md:11-12`; `docs/architecture/service-map.md:60` |
| Out to platform-service | Reads `checkBeforeSend` and `toolWritesNeedApproval` live, and asks the access check whether an asker holds Approvals · decide; an unreadable `checkBeforeSend` counts as on | `docs/architecture/service-map.md:61` |
| Event emitter | `tool_access.requested` and `tool_access.revoked` from `modules/review_events.py` | `docs/architecture/service-map.md` (event table) |

## Invariants that must hold

| Invariant | Source |
|---|---|
| One egress: https on 443 to an allow-listed host, resolved once, connected to the checked address; no proxies, no redirects | `services/tools-service/CLAUDE.md:71` |
| OPA refuses a write without an approval token for exactly this input; a test for a new write path pairs the refusal with the success | `CLAUDE.md:72` |
| Secrets are written once, never read back, scrubbed from upstream answers, every use audited | `CLAUDE.md:73` |
| An account's credentials go only to the scheme, host and port of its `baseUrl` | `CLAUDE.md:74` |
| A plugin that fails to load is logged and the others still load | `CLAUDE.md:75` |

## Known traps

| Trigger | What to do | Source |
|---|---|---|
| A plugin tool refused before anything is sent | Name the refusal's side `ours` or use a code in `REFUSED_BEFORE_SENDING`; with neither, a plugin failure or unknown code is read as may-have-run and a Redrive never resends it | `TRAPS.md:3` |
| A new caller of the gateway | Register its service in the gateway policy | `TRAPS.md:4` |
| A team key's tool call | Audit it as the team, not a person | `TRAPS.md:5` |
| A People read | Name its team and a typed result; give it a budgets row | `TRAPS.md:7` |
| A new `GET` route | Add its `budgets.toml` row | `TRAPS.md:8` |
| Importing `ops_agents.activities` (`registry.py:15`, `tools.py:12`, `__main__.py:17`) | A known departure: the service does not yet stand alone, and its gateway tests live in `agents-service/tests/gateway` | `CLAUDE.md:79-81` |

`CLAUDE.md` above is `services/tools-service/CLAUDE.md`.
