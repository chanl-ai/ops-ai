# agents-service: working rules

Status: current.

The agents service (`ops_agents`, :8700) owns agents, workflows and their versions, chat, threads and the runs that
execute them, cases, task types, Reviews, guardrails, skills, memories, widgets and channels (mailboxes, the
embedded chat). It runs as two processes from one code base: the API (`python -m ops_agents.api`) and the workflow
worker (`python -m ops_agents.api.worker`), which claims `engine_work` and runs workflows with `packages/ops_engine`.

It does not make tool calls or model calls itself: every tool call, read or write, goes through tools-service's
gateway (`activities/gateway.py`), and model calls go through models-service when `OPS_MODELS_URL` is set. Shared
service rules: [services/CLAUDE.md](../CLAUDE.md). Cross-folder rules: [root guide](../../CLAUDE.md#folder-guides).

## Code

| Path | Holds |
|---|---|
| `src/ops_agents/api/app.py` | `create_app` (`:459`): the FastAPI app, wiring of stores, gateway, models and background loops |
| `src/ops_agents/api/routers/` | One router per area (agents, chat, workflows, cases, reviews, tasks, widgets, mailboxes, ...) |
| `src/ops_agents/api/` (other modules) | Chat turns, leases and the sweeper, timers, metering, the journal, the worker, review and publish flows |
| `src/ops_agents/api/auth.py` | The route dependencies: `caller` (`:55`), `caller_in(area)` (`:61`), which still asks a service token for `<area>:view` |
| `src/ops_agents/store/` | All database code; `store/tenancy.py:30` names the tenant role `ops_runtime_tenant` |
| `src/ops_agents/graphs/` | LangGraph graphs (`agent_wrapper`, `simple_workflow`, `complex_workflow`), JSON definitions, versions |
| `src/ops_agents/activities/` | Tool, knowledge and gateway calls the graphs and the agent kernel make; the seed catalogue loader |
| `src/ops_agents/domain/`, `app/` | The first pieces moved into the onion layout (evals) |
| `seed/` | Dev records loaded at start: agents (`chat_agents.json`), workflows, case and task types, guardrails, skills, widgets, mailboxes |
| `migrations/` | Alembic chain, version table `alembic_version`; row security policies for the run tables |
| `experiments/` | `e<n>_*.py` experiments, run with `make experiment E=<n>` from the root |
| `scripts/` | `check_standards.py`, `check_openapi.py`, `scripted_server.py` (the service on the scripted model, used by use cases) |
| `tests/` | `api/`, `unit/`, `engine/`, `store/`, `timers/`, `checkpointer/`, `gateway/` (tools-service's gateway tests), `conformance/`, `loader/`; fixtures only in `tests/fixtures/` |

Layer order inside the module, enforced by `scripts/check_standards.py`: `ops_engine` → `ops_agents.domain` →
`ops_agents.app` → `ops_agents.activities` → `ops_agents.graphs` → `ops_agents.store` → `ops_tools` →
`ops_agents.api`. The rest of the code is not yet in the domain/app/adapters/api shape the service map asks for
([steps left](../../docs/architecture/service-map.md)). `api/ops_tools.py` holds the Ops assistant's tools; it is
unrelated to the `ops_tools` package of tools-service.

A route answers with a stream of events only through `event_stream` (`api/sse.py`); the same check refuses a route
that calls `EventSourceResponse` itself.

## Run, test, lint

From this folder (`make help` lists every target):

| Task | Command |
|---|---|
| Serve in the foreground on :8700 | `make stop` (the `make up` copy), then `make run` |
| The workflow worker in the foreground | `make worker` |
| One test file | `make test T=tests/test_seed_folders.py`, or from the root `make test PKG=services/agents-service T=tests/test_seed_folders.py` |
| One test | `make test T='tests/api/test_chat.py::<name>'` |
| Lint, types | `make lint`, `make typecheck` |
| Standards (layers, env reads, fixtures, every route authenticated) | `make standards` |
| OpenAPI gate / regenerate | `make openapi-check` / `make openapi` (then `make sdk` at the root) |
| The embedded chat loader in a real browser | `make loader-test` |
| Everything but the tests (what CI runs beside the test shards) | `make checks` |
| Apply the chain | `make migrate` (the root `make migrate` applies every chain) |
| New revision | `make migration NAME="add case table"` from the root |
| Background process | `make logs FOLLOW=0`, `make health` |

A bare `uv run pytest` refuses to start on any PostgreSQL database except the test database
(`tests/test_live_database_guard.py`); go through `make test`, which makes one. Most API tests run on in-memory SQLite
with the scripted model from `tests/conftest.py:143`; the gateway, checkpointer, timer and lease tests need
PostgreSQL, which `make test` provides. No test makes a real model call.

## Try it as a person

```bash
make api GET /v1/agents AS=builder SVC=agents Q='pageSize=5'
make api GET /v1/cases AS=viewer SVC=agents Q='pageSize=5'
make chat-agents AS=james                      # what New chat offers this person
make chat AS=james SAY='Reply with the single word ok.'   # one turn on the team's default agent
```

`make chat` runs one turn through the routes the chat screen calls (`/v1/chat/agents`, `/v1/chat/threads`,
`/v1/chat/threads/{id}/messages` as server-sent events) and prints the tool calls; it reaches a real model when the
stack's chat alias points at one. Reference: [make/CLAUDE.md](../../make/CLAUDE.md).

## Rules for this service

| Rule | Detail |
|---|---|
| Graphs on threads | An agent, a workflow and a chat session all run as a graph on a thread: create a thread, run or resume it with a stream, read its state (`/v1/threads`, `/v1/threads/{id}/runs/stream`, `/v1/threads/{id}/state`) |
| Human steps | A human step pauses the graph with an interrupt; it resumes only through a review decision |
| Approval tokens | A write tool call carries an approval token bound to its input hash and the run's lease generation; tools-service refuses a stale one |
| Definitions are data | Agents, workflows, guardrails, skills, task and case types are records seeded from `seed/`, never code |
| Experiments | Each `experiments/e<n>_*.py` has a write-up under 60 lines in `docs/services/agents-service/experiments/`; its code stays only while `make verify` is green |

## Known traps

- A thread run inside its parent's tool call => it inherits the parent's run context; give it its own thread and lease number together (`on_its_own_thread`), which keeps the parent as a starter so a Stop of it ends the case's agent turns (not the case, nor its tool steps)
- `make test` given `OPS_PORT_OFFSET` => it starts a second set of containers for that offset; run it without
- A route reads another service with the service token on a person's behalf (chat attachments, batch CSVs, test email attachments) => that service's person checks are skipped; pass what it returns through `ops_files_client.readable_by` for the person before using it
- A migration that creates a tenant or team table => create its SQL Server security policy after the table (`mssql_predicates_ddl`, then `isolation_ddl`) and drop it before the table (`isolation_drop_ddl`); SQL Server refuses to drop a table a policy is bound to (error 3729), and only the store-mssql CI job runs that path
- A store helper that takes a team list, or a new team-owned table such as an outbox or schedule table => an empty team list reads every team, so pass the caller's teams and test the empty case; add a new table to the team-boundary list and regenerate the store inventory
- A list route that accepts `search` => pass the search columns to `list_page`; five lists took the parameter and ignored it
- Asking whether a write ran => a call a reviewer rejected is stored as `success` with words for its output, so read the output too (`chat_history._edits`), not the status alone
- A reply that gains a field => its pin test fails; run once with `AGENTS_REPIN=1`, read the fixture diff, commit it
- A chat write that waits for approval => save the wait before drawing its card, or the card reads waiting while the write runs
- A worker loop or queue supervisor => start it through `background.start` and hold the task; an unreferenced task is dropped
- A new `GET` route => add its row to `budgets.toml`, and open no second transaction in its session check; `tests/api/test_statement_budget.py` fails any route without a row
- A store change (tables, repositories, migrations, queries) pushed after `make ci-local` alone => ci-local lists `store-mssql` as skipped, so run `deploy/database/mssql_remote.sh test services/agents-service -q <tests>` before the push
- A publish or run of a tool step with no gateway => every deployment sets `OPS_GATEWAY_URL`; without it the publish check reads the in-process catalogue, which holds no platform or app tool, and refuses the step naming the missing gateway, and the runner calls no tool step (`NoGatewayError`); a use case that publishes or runs a tool step starts `tools()` and passes `gateway_url`, as uc-223 and uc-620 do
- A workflow step that pauses for a person => an agent turn's plan pause becomes plan_review (`engine_agents.turn`) and any other pause goes to the error port, never retried (it pays the model again); a review editable on a one-record read's `fields` gets the console's `[{values}]` put back on the fields by `engine_reviews.correction`, and `_corrected` reads that dict, so code that reads `edited` accepts both shapes
- A reader of the publish requests that name an agent version => count only requests made since that copy's `saved_at` (`publish_requested`, `rejected_versions`); a discard keeps decided requests, and the next draft reuses their number, so an uncut read marks it rejected
- A new field on the agent spec => `tests/api/test_agent_changes_every_field.py` fails until the field has a change line, or a reason in `LEFT_OUT` when no version holds it; a block the export adds to read also breaks each use case that compares an exported file whole (uc-962, uc-agents-2), so run those layers

## Reference docs

| Doc | Covers |
|---|---|
| [docs/services/agents-service/overview.md](../../docs/services/agents-service/overview.md) | What is built and where the code differs from the specs |
| [design.md](../../docs/services/agents-service/design.md), [chat-streaming.md](../../docs/services/agents-service/chat-streaming.md) | Design and the chat stream format |
| [workflow-node-coverage.md](../../docs/services/agents-service/workflow-node-coverage.md) | Which workflow nodes run |
| [docs/architecture/workflow-runner.md](../../docs/architecture/workflow-runner.md) | The engine and the worker |
| [docs/architecture/human-in-the-loop.md](../../docs/architecture/human-in-the-loop.md) | Reviews and approval tokens |
| [docs/usecases/agents-service/](../../docs/usecases/README.md) | 75 use cases, `make usecase-test UC=<id>` |
| [openapi.json](openapi.json) | The API, checked by `make openapi-check` |

Known differences from the docs: the overview says `migrations/` still holds tools-service's tables; tools-service
now has its own chain (`alembic_version_tools`), and only the gateway tests remain here in `tests/gateway`.

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [layers and ownership](../../docs/architecture/standards/layers.md) (`LY1` to `LY10`), [API contracts and models](../../docs/architecture/standards/api-and-models.md) (`AP1` to `AP7`, `MD1` to `MD4`), [data access](../../docs/architecture/standards/data-access.md) (`DA1` to `DA13`), [tenant isolation and access](../../docs/architecture/standards/tenancy-and-access.md) (`TN1` to `TN5`, `AC1` to `AC5`), [errors, logging and observability](../../docs/architecture/standards/observability.md) (`OB1` to `OB6`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
