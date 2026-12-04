# agents-service: owner, contracts, invariants, traps

Status: current, written 2026-12-04 from the code and docs cited on each line. A line marked "unsure" was not checked
in code. Read by `ops-architect` and by builders mid-build; the service's working rules are in
[services/agents-service/CLAUDE.md](../../../services/agents-service/CLAUDE.md).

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
| API shape | `openapi.json` is checked by `make openapi-check`; a reply that gains a field fails its pin until `AGENTS_REPIN=1` is run and the diff read | `services/agents-service/CLAUDE.md:91,109` |

## Invariants that must hold

| Invariant | Where it lives |
|---|---|
| A graph runs on a thread; a human step resumes only through a review decision | `services/agents-service/CLAUDE.md:79-80` |
| A write carries an approval token bound to its input hash and the run's lease generation; a stale one is refused | `services/agents-service/CLAUDE.md:81` |
| Definitions are data seeded from `seed/`, never code | `services/agents-service/CLAUDE.md:82` |
| Chat use: every role of the agent's team may chat with it; a key holds no chat cell; a person in another team is refused. Every path that starts, continues or moves a conversation onto an agent calls `require_chat_use` for the agent's team | `api/auth.py:376`; called at `api/routers/chat.py:469` (start) and `:582` (hand over to another agent); a viewer without `workflows.run` is checked the same way for a turn by `require_agent_turn` (`api/auth.py:318-327`) |
| A retry or regenerate of a turn is a turn: it passes the same access checks as a fresh one | stated here as the invariant; the regenerate branch is `api/routers/chat.py:754-798`. Unsure: whether `chat_turn` reaches the chat-use check only through `_thread_row` (`chat.py:140`), which was not read to its end |
| Every route is authenticated; layers run `ops_engine` to `domain` to `app` to `activities` to `graphs` to `store` to `api` | `services/agents-service/CLAUDE.md:32-34`, enforced by `make standards` |
| Tenant tables are read and written as `ops_runtime_tenant` under row security | `services/agents-service/src/ops_agents/store/tenancy.py:10` |

### Example: a plan-to-code gap a stated invariant would have caught

The chat retry passed its own tests, but review found it skipped the chat-use check the design required. The tests
exercised the retry's own behaviour, and no test or page said that every route which takes a turn must pass
`require_chat_use`, so nothing compared the new path with the design. With the invariant in the table above, an
architect names it in the plan ("a retry passes `require_chat_use` for the agent's team") and the test designer takes
it as a testable statement: a viewer of another team who retries a turn is refused. This account comes from the review
that found it; the retry's code at the time is not quoted here.

## Known traps

| Trigger | What to do | Source |
|---|---|---|
| A store helper that takes a team list | An empty list reads every team: pass the caller's teams and test the empty case | `CLAUDE.md:88` |
| A migration that creates a tenant or team table | Create the SQL Server policy after the table and drop it before | `CLAUDE.md:87` |
| A new team-owned table | Add it to the team-boundary list and regenerate the store inventory | `CLAUDE.md:89` |
| A list route that accepts `search` | Pass the search columns to `list_page` | `CLAUDE.md:90` |
| A chat write that waits for approval | Save the wait before drawing its card | `CLAUDE.md:92` |
| A worker loop | Start it through `background.start` and hold the task | `CLAUDE.md:93` |
| A new `GET` route | Add its `budgets.toml` row; no second transaction in the session check | `CLAUDE.md:94` |
| A tool step with no gateway | Every deployment sets `OPS_GATEWAY_URL` | `CLAUDE.md:96` |
| A workflow agent step whose turn pauses | Never retry a paused turn: it pays the model again | `CLAUDE.md:97` |

Paths without a prefix are under `services/agents-service/` (`CLAUDE.md` there; `api/` and `store/` under `src/ops_agents/`).
The guide cites `create_app` at `api/app.py:243`; the code has it at `:459` (unsure which is current for other cites in it).
