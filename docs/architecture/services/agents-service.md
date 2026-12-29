# agents-service: owner, contracts, invariants, traps

Status: current. Facts come from the code and docs cited on each line. A line marked "unsure" was not checked
in code. Read by `ops-architect` and by builders mid-build; the service's working rules are in
[services/agents-service/CLAUDE.md](../../../services/agents-service/CLAUDE.md).
`TRAPS.md` below is the file beside that guide.

## Owner

| What | Where |
|---|---|
| Owns agents, workflows and their versions, chat, threads, runs, cases, task types, Reviews, guardrails, skills, memories, widgets and channels | `services/agents-service/CLAUDE.md:5-8`; `docs/architecture/service-map.md:20` |
| Two processes from one code base: the API and the workflow worker | `services/agents-service/CLAUDE.md:7-8` |
| Makes no tool or model call itself | `services/agents-service/CLAUDE.md:10-11` |

## Contracts

| Contract | Fact | Source |
|---|---|---|
| Tool calls | Every call leaves through tools-service with an approval token per write | `docs/architecture/service-map.md:57`; `activities/gateway.py` named at `services/agents-service/CLAUDE.md:10` |
| Model calls | Through models-service when `OPS_MODELS_URL` is set | `services/agents-service/CLAUDE.md:11` |
| Events in | `POST /v1/events`; only the owners in `EVENT_OWNERS` may report a prefix, else 403 `event_not_owned` | `services/agents-service/src/ops_agents/api/service_events.py:156`; `docs/architecture/service-map.md:52` |
| Team usage | `GET /v1/teams/usage` answers platform-service for the token's team only; no answer refuses the delete | `docs/architecture/service-map.md:64` |
| API shape | `openapi.json` is checked by `make openapi-check`; a reply that gains a field fails its pin until `AGENTS_REPIN=1` is run and the diff read | `services/agents-service/TRAPS.md:7` |

## Invariants that must hold

| Invariant | Where it lives |
|---|---|
| A graph runs on a thread; a human step resumes only through a review decision | `services/agents-service/CLAUDE.md:79-80` |
| A write carries an approval token bound to its input hash and the run's lease generation; a stale one is refused | `services/agents-service/CLAUDE.md:81` |
| Definitions are data seeded from `seed/`, never code | `services/agents-service/CLAUDE.md:82` |
| Chat use: every role of the agent's team may chat with it; a key holds no chat cell; a person in another team is refused. Every path that starts, continues or moves a conversation onto an agent calls `require_chat_use` for the agent's team | `api/auth.py:376`; called at `api/routers/chat.py:469` (start) and `:582` (hand over to another agent); a viewer without `workflows.run` is checked the same way for a turn by `require_agent_turn` (`api/auth.py:318-327`) |
| A retry or regenerate of a turn is a turn: it must pass the chat-use check a fresh turn passes | Gap today: `chat_turn` (`api/routers/chat.py:747`) reads the thread with `_thread_row` (`:752`) and never calls `require_chat_use`; the regenerate branch is `:754-798`. Only start (`:469`) and hand over (`:582`) call it. What `chat_row` checks was not read |
| Every route is authenticated; layers run `ops_engine` to `domain` to `app` to `activities` to `graphs` to `store` to `api` | `services/agents-service/CLAUDE.md:32-34`, enforced by `make standards` |
| Tenant tables are read and written as `ops_runtime_tenant` under row security | `services/agents-service/src/ops_agents/store/tenancy.py:10` |

### Example: a plan-to-code gap a stated invariant catches

A chat retry can pass its own tests while skipping the chat-use check the design requires, because the tests exercise
the retry's behaviour and nothing states that every path which takes a turn must pass `require_chat_use` for the
agent's team. With the invariant in the table above, the plan names it ("a retry passes `require_chat_use`") and the
test designer takes it as a testable statement: a person of another team who retries a turn is refused. The turn path
in `chat_turn` is the place to check against it.

## Known traps

| Trigger | What to do | Source |
|---|---|---|
| A store helper that takes a team list | An empty list reads no rows: pass the caller's teams | `TRAPS.md:5` |
| A migration that creates a tenant or team table | Create the SQL Server policy after the table and drop it before | `TRAPS.md:4` |
| A new team-owned table | `test_team_boundary.py` finds it; list there only an exception, and regenerate the store inventory | `TRAPS.md:5` |
| A list route that accepts `search` | Pass the search columns to `list_page` | `TRAPS.md:6` |
| A chat write that waits for approval | Save the wait before drawing its card | `TRAPS.md:8` |
| A worker loop | Start it through `background.start`, inside a lifespan that holds `background.supervisor()` | `TRAPS.md:9` |
| A new `GET` route | Add its `budgets.toml` row; no second transaction in the session check | `TRAPS.md:10` |
| A tool step with no gateway | Every deployment sets `OPS_GATEWAY_URL` | `TRAPS.md:12` |
| A workflow agent step whose turn pauses | Never retry a paused turn: it pays the model again | `TRAPS.md:13` |

Paths without a prefix are under `services/agents-service/` (`CLAUDE.md` there; `api/` and `store/` under `src/ops_agents/`).
