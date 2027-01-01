# Agents service

Status: current, checked against the code on 2026-11-18. Built: agents, workflows and their versions, chat, threads and engine runs, Human Tasks, cases, channels, triggers, memory and activity. Partial: Reviews and Cases live here until the planned `ops_hitl` package. Not built: model-key admission before a thread opens.

The agents service runs the work. It keeps every agent and workflow a team builds, with their versions and who may
publish them; it runs chat turns and workflow runs, pauses them for a person when a step needs a decision, and picks
them up again after a restart. Every tool call an agent or a workflow makes goes out through the tools service, every
model call through the models service, and every file through the files service, so this service holds no system's
credentials of its own.

## At a glance

| Item | Detail |
|---|---|
| Owns | The registry (agents, workflows, guardrails, skills, widgets, their versions and publish requests); threads, runs, the engine's runs, steps and work; reviews and their decisions; cases, case types and task types; channels, widget deployments, mailboxes and trigger events; memories; usage and thread budgets; service events; activity; evaluations |
| Ports | 8700 for the API (`OPS_PORT`); a worker process with no HTTP runs workflows from `engine_work` (`make -C services/agents-service worker`) |
| Code | `services/agents-service` (`ops_agents`), with `ops_agent_kernel` (chat turns), `ops_engine` (workflow runs), `ops_checkpointer` (LangGraph state), `ops_service_kit` and `contracts` |
| Database | Own migration chain (`services/agents-service/migrations`, the default `alembic_version` table). Its store modules and the tables each defines are listed in the generated [inventory](../../architecture/data.md#inventory); it also creates the `ops_engine` tables (`engine_definitions`, `engine_runs`, `engine_steps`, `engine_work`, `engine_waits`) and the checkpointer's (`ops_checkpoints`, `ops_checkpoint_writes`, `ops_checkpoint_fences`) |
| Isolation | Every transaction runs as `ops_runtime_tenant` (`services/agents-service/src/ops_agents/store/tenancy.py:35`), the role the checkpointer's row-level security uses too (`packages/ops_checkpointer/src/ops_checkpointer/saver.py:57`); the team policy on every team-owned table is checked by `scripts/tests/test_team_boundary.py` |
| Secrets it holds | Its model key for models-service (`OPS_MODELS_KEY`), or a provider key on the direct path; the HMAC key that signs its step-up, widget-session and resume-link tokens (`OPS_SESSION_TOKEN_KEY`, held by no other service). It holds no key that signs approvals: it asks the gateway (`POST /v1/approvals`), which decides the call again and mints; its service signing key. Widget mint keys, which a bank's server uses to start widget chats, are stored as a SHA-256 of the secret only (`services/agents-service/src/ops_agents/store/widget_keys.py`). No system's credentials: mailbox passwords and app accounts stay in tools-service |
| Calls out to | tools-service (`POST /v1/calls` for every tool call, grantable operations, mailbox reads); models-service (every turn and AI step); kb-service (grounding and the knowledge tools); files-service and documents-service (attachments and Extract from file); platform-service (people's names, API key summaries, policies, acting-for tokens) (`scripts/stack.sh:132`) |
| Called by | The console, the embed app, the SDK and CLI; tools-service (`GET /v1/workflow-refs`, `POST /v1/publish-requests`); platform-service (`GET /v1/teams/usage`) |
| Events it receives | `POST /v1/events` from tools-service, files-service, documents-service and kb-service, each limited to the names it owns (`EVENT_OWNERS`, `services/agents-service/src/ops_agents/api/service_events.py:145`), and `POST /v1/platform-events` from platform-service and tools-service (`team.created`, `policy.changed`, `api_key.changed`) |
| Events it sends | None to other services. It records its own `task.*` events, `task.reminder` among them, which start its own workflows |
| When something is down | Without a model key the service starts, `/health` reports the missing key and sending a message answers 503. Without kb-service, opening a thread on knowledge answers 503 `knowledge_unavailable`. Without files-service and documents-service, a message with attachments answers 503. A paused thread survives a restart, since its state is saved after every step |
| Routes | API reference tab, HTTP API › Agents and workflows, built from `services/agents-service/openapi.json` |
| Design | [Design page for Human Tasks](design.md), [chat streaming](chat-streaming.md), [workflow node coverage](workflow-node-coverage.md), and the [runtime](../../architecture/runtime.md) architecture page |

```mermaid
flowchart LR
  console[Console, embed, SDK] --> api[agents-service API]
  api --> kernel[Chat turn: agent kernel]
  api --> engine[Workflow run: engine_work]
  engine --> worker[Worker process]
  kernel --> tools[tools-service gateway]
  worker --> tools
  kernel --> models[models-service]
  worker --> models
  worker -->|a step waits for a person| review[Human Task]
  review -->|decide| worker
```

## Run and test it alone

| Task | Command |
|---|---|
| Serve on :8700 in the foreground | `make -C services/agents-service run`; on the stack, `make restart SVC=agents` |
| Run the worker in the foreground | `make -C services/agents-service worker`; on the stack, `make restart SVC=worker` |
| Apply its migrations | `make -C services/agents-service migrate` |
| Tests on the test database, tools-service's gateway tests in `tests/gateway` among them | `make -C services/agents-service test` (needs `make db-up`; `T=` names files) |
| Lint, strict types, the chat loader in a real browser, the standards check, the OpenAPI gate and the tests | `make -C services/agents-service verify` |
| Regenerate `openapi.json` | `make -C services/agents-service openapi` |
| End-to-end chat against the running service | `uv run python scripts/prove-chat.py` in `services/agents-service` |
| Three graphs through the four calls, plus a kill-and-resume | `uv run python scripts/prove-graphs.py` in `services/agents-service` (needs a model key) |
| Regenerate the dependency list | `make -C services/agents-service sbom` (writes [dependencies](../../architecture/dependencies.md)) |

Real model calls are capped at 10 per experiment unless more are approved; everything else runs on the scripted model
in `services/agents-service/tests/conftest.py`. The seeded agents, granted seeded operations, are in
`services/agents-service/seed/chat_agents.json`; the fixtures the unit tests run on stay in
`services/agents-service/tests/fixtures/seed/`.

## Code

| Module | Role |
|---|---|
| `services/agents-service/src/ops_agents/api` | FastAPI app, routers (chat, graphs, reviews, timers), chat turns, leases and sweeper, timers, metering, journal |
| `services/agents-service/src/ops_agents/graphs` | LangGraph graphs `agent_wrapper`, `simple_workflow`, `complex_workflow`; JSON definitions, versions, SLA settings |
| `services/agents-service/src/ops_agents/activities` | Tool, knowledge and gateway calls the graphs and the kernel make; seed catalogue loader |
| `packages/ops_agent_kernel/src/ops_agent_kernel/present.py` | The built-in `present(shape, data, hint?)` tool every turn offers: the model returns a comparison table as `rows`, a figure as `metric`, a record or a series, and the turn emits it as a widget part with no tool result behind it. The chat shows only the part, never a tool card for it; a malformed part is refused as a tool error |
| `services/agents-service/src/ops_agents/store/outbox.py` | `agents_outbox`: the audit entries of each step of a publish, schedule saves and clears, a change of an agent's owner or data class, and an agent's grant of all of its team's knowledge bases, written with the change and delivered to platform-service by the worker's `agents_relay` |
| `migrations/` | Its own Alembic chain (the default `alembic_version` table), which also creates the `ops_engine` tables and the checkpointer's tables |
| `tests/` | API, unit, checkpointer, gateway and timer tests; `tests/fixtures/` is the only place fixture data lives |
| `experiments/` | Experiment scripts; their write-ups are in `experiments/` next to this page |

Libraries it uses: `packages/ops_agent_kernel`, `packages/ops_engine`, `packages/ops_checkpointer`,
`packages/ops_service_kit`, `packages/contracts`.

## Graphs on four calls

Chat agents and workflows also run as LangGraph graphs on threads, through four calls that mirror LangGraph Server.
State is saved after every node by the checkpointer, so a pause survives a restart.

| Call | Does |
|---|---|
| `POST /v1/threads` `{graph, metadata}` | Creates a thread for `agent_wrapper`, `simple_workflow` or `complex_workflow` |
| `POST /v1/threads/{id}/runs/stream` `{input}` or `{resume}` | Runs or resumes; SSE of `{event, runId, seq, node?, data?}`; a repeated `runId` replays. An agent's thread takes only the caller's fields in `input` (`api/agent_input.py`), others 422 `input_not_accepted`. The document types each frame (`ops_contracts/thread_events.py`): `plan`, `mode` and `handoff` data typed, any other event an envelope with open data |
| `POST /v1/threads/{id}/runs/{runId}/cancel` | Stops a running run from any process (`api/turn_stop.py`): its agent turn makes no further model or tool call and ends with `turn.stopReason` `cancelled`; a chat reply reads `stopped: true`. 409 `run_finished` once it ended or paused; 404 for a thread the caller cannot read. SDK `ops.chat.stop(thread, run)`, CLI `opsai chat stop THREAD RUN`; the run id is the `runId` of the chat's `start` frame |
| `GET /v1/threads/{id}/state` | Values, next nodes, pending interrupt |
| `GET /v1/threads?graph=` | Lists threads |

## Settings

| Setting | Env | Default |
|---|---|---|
| Database | `OPS_DATABASE_URL` | `postgresql+asyncpg://ops:ops@localhost:5477/ops_runtime` |
| Port | `OPS_PORT` | `8700` |
| Model | `OPS_MODEL_ALIAS` | `default` (`packages/ops_service_kit/src/ops_service_kit/settings.py:172`); on the direct path a `claude-*` alias selects Anthropic |
| Model key | `OPS_MODELS_URL` and `OPS_MODELS_KEY` send every turn through models-service (the stack sets both); without them the direct path reads `OPENAI_API_KEY`, or `ANTHROPIC_API_KEY` for a `claude-*` alias | none |
| Tool gateway | `OPS_GATEWAY_URL` | none: tools then run in process from the fixture catalogue (unit tests only); the stack sets tools-service |
| Seed directory | `OPS_SEED_DIR` | `services/agents-service/seed/` in dev; unset outside dev, so production starts empty. Tests name `tests/fixtures/seed/` |
| Seeded agents | `OPS_AGENTS_SEED_FILE` | `chat_agents.json` in the seed directory |
| Tool search (install flag `tool_search`) | `OPS_FLAGS` naming `tool_search`; `OPS_TOOL_SEARCH_ABOVE` | off. On, an agent with more granted tools than `OPS_TOOL_SEARCH_ABOVE` (default 30; 0 means always; at most 120), or whose schemas pass `OPS_TOOL_SEARCH_TOKENS` (default 12000, estimated at 4 characters a token), is sent none of their schemas: the kernel's tool search (`ops_agent_kernel/search.py`, the same word scoring as `search_tools`) reveals the ones the model finds, which it then calls by their own name through the same approval, sign-in, budget and audit. An agent's pinned tools (Always offer on its Tools tab) stay in every request: in name order, each one that still fits the token budget and keeps the offered tools, with `search_knowledge`, at or under `OPS_TOOL_SEARCH_ABOVE`. A pin past either limit is deferred and found by `search_tools` like any other grant; the run trace does not mark it. A name outside the grants is recorded as a failed call with server `none` and nothing is sent (uc-610) |
| Repeated tool calls (install flag `tool_rules`) | `OPS_FLAGS` naming `tool_rules` | off: the second call of a tool with the same input in one reply is answered from the first, and the agent is offered no system tool after it. On, a call made in a second model step leaves the tools open and one made in a third closes them; equal calls of one step count once (`ops_agent_kernel/tool_runner.py`, `repeat`). A read that failed because the app did not answer, could not be reached or had an error of its own (`may_pass` in `api/error_words.py`) is sent again, in three steps at most, and the fourth closes the tools; any other failure, such as a missing sign-in, a rate limit or a 4xx answer but 408, counts like a result. A read made before a change to the same app does not count. A change is never sent again by this rule. The count starts again after a pause. The agent that drafts agents follows the flag too |

Values carry the `OPS_` prefix because a shared secret store may already define `DATABASE_URL` for another
service. Without a model key the service starts, `/health` reports the missing key and sending a message returns 503.

## Cases and Reviews

The console's Cases runs and Reviews read runtime threads through `ops_agents/api/hitl_facade.py`, on the console's
own paths, so `NEXT_PUBLIC_OPS_CASES_API_URL` points those two areas here while the rest stays on the mock. Rows are
built server-side from each thread's state, run journal, SLA timers and decisions. These routes move into the planned `ops_hitl`
package, which agents-service will host.

| Route | Does |
|---|---|
| `GET /runs?view&workflowId&state&queue&parent&search&page&pageSize` | Workflow threads as `RunRow`s with view counts and facets; chat threads excluded; `parent` lists one thread's child cases |
| `GET /runs/{id}` | One `RunRow` with its node steps for the run sheet, its `parentThreadId`, and `children` with each child's current outcome |
| `GET /reviews?view&…`, `GET /reviews/{id}` | Paused review steps and recorded decisions as `Review`s. A case review's title is the case subject; `amount` is the proposed call's amount, null while a workflow run's choices that send different amounts wait, or while only one named choice sends a call; `options` declares each option's call, editable inputs and whether it asks a step-up; `calls` and `error` carry the case's proposals and the last failed call; `slaMinutes` is null when the step set no SLA. A row paused before declarations existed stores option names; they are resolved against the thread's pinned version (the declaration belongs to the workflow version, not the row), and a name the version no longer declares lists the review with `optionsError` and refuses that decision, never a 500 |
| `POST /reviews/{id}/decision` | Records the decision (keyed by the interrupt id), then resumes the thread under a run id derived from it. A failed resume leaves the decision standing and a repeat retries it once. A step with options takes `decision: <option>` and `inputs`, validated against the option's declaration, and is recorded as approved with `option`. A step-up token is needed when the chosen call's policy or the workspace asks for one (`stepUp`); `returned` is refused |
| `POST /reviews/bulk-decision`, `POST /reviews/assign` | Bulk decide per id; assignment reports every id skipped until `ops_hitl` owns it |

A read no model reply answered pauses a review whose read carries `reason` (`{code, message, cause, tries}`) with every
value empty. `POST /reviews/{id}/decision` Approve of such a step answers 400 `required_fields_empty` with
`details.fields` until each required field has a value, checked on the reviewer's `edited` records, else on the paused
read. For a read the model did answer, Approve is held only when the team set the `confirmNeedsRequired` policy to
`every`. The same check applies to a typed action that declares `requires: required_fields_filled`, which holds every
read whatever the team chose. An action has one `requires`, so `document_check` (`key_fields_confirmed`) holds a failed
read through this check and a key-field read through the confirmations; a type that names `required_fields_filled`
instead drops the confirmations, and no seeded type does. Mark exception, Reject and the other options are never held. A bulk decision lists such an id under `skipped` with the message.
`ops_contracts.field_values.has_value` decides what counts as a value (`ops_agents/api/engine_reviews.py`,
`tests/engine/test_required_fields_empty.py`, `tests/unit/test_review_document_read.py`).

Building a row reads each thread's state and journal, so a list costs a few queries per thread. That is fine at
demo volume and is the first thing to replace with stored columns.

## A case assembled for its page

`GET /v1/cases/{id}` (`api/case_page.py`, `store/case_links.py`) returns the case assembled for the case page,
so the console joins nothing. It keeps every key the route returned before (`fields` as a name-to-value map, `events`,
the clocks as seconds left) and adds:

| Key | What it holds | Read from |
|---|---|---|
| `caseType` | The case type and version the case was opened with | `cases.type_id`, `type_version` |
| `typedFields` | Each field with label, type, display text and raw value, in the case type's order, then any value the type does not declare in the order it was set | `case_fields.py`: the extraction field types plus `file` and `link`; money and numbers grouped, a rate with its percent sign (`21.4%`), dates as ISO |
| `owner`, `team`, `customer` | Names, not ids; the customer links the case list filtered to them | platform-service people and team names |
| `sla` | Each clock's state (running, met, breached, paused), due time, seconds left and when it was met | the case row |
| `waiting`, `nextAction` | The Human Tasks the case's runs wait on, each linking its task page; the first is the next action | review views of the case's runs, at most 10 |
| `actions` | A Human Task that would call a tool is a drafted action, with its status and approvals; it is decided on its task page | the same review views |
| `links` | Its runs with their workflow names, the files their input named, the emails that started them, and cases linked to it or open for the same customer in its team (5 at most), each with an `allHrefs` entry | one query per list |
| `workflow` | The workflow whose run opened the case | the opening run |
| `activity` | The five newest lines of Activity filtered to the case, with the actor's name, and its total | `GET /v1/activity?case=` |
| `permissions` | `assign`, `changeStatus`, `close`, `note`, each from `can()` | the caller's roles in the case's team |

A case reads in the same number of queries whatever it holds (`tests/api/test_case_page.py`, 1 run against 30). Not
yet: `edited` is false for every field, since case values are written only by workflow steps; files carry no type,
size or scan result, which the viewer link shows.

Case types (`/v1/case-types`, `store/case_types.py`) are versioned records like task types, on the same store
(`store/typed_records.py`). Both are kept per team, keyed (tenant, team, id): each team holds its own copy
of the seeded ones in `seed/task_types.json` and `seed/case_types.json`, made on the team's first read, and creates,
saves and publishes its own with `workflows.create`, `edit` and `publish`; no team reads another team's types. An
Open case step names one with `caseType`; the case pins its newest published version, and a type with none takes the
error port (`case_type_unknown`). uc-251 runs it end to end.

## Jobs

`GET /v1/jobs` (`api/routers/jobs.py`, `store/jobs.py`) lists the acting team's workflow runs in the record every
service answers its background jobs in (`ops_service_kit.jobs`), newest first. Waiting, running and stuck runs are always
listed, finished ones for 30 days or from `since`. `team=all` needs `activity.view` in every team.
`POST /v1/jobs/{id}/retry` is the run's redrive when it failed and its retry when it is stuck; `/cancel` is the run's own.

## Activity

`GET /v1/activity` (`api/routers/activity.py`, `store/activity.py`) lists everything that happened as one
paged list, newest first: one SQL union over the tables that record each kind, so the console neither merges lists
nor counts rows itself. Filters: `kind`, `status` and `source` (`type:id`) repeat; `team` is the selected team, `all`
for every team the caller is in, or one of them; `since` and `until` bound `at`. `facets.kind` and `facets.status`
count under the other filters, which is what a page's "View activity (n)" button reads. `case` keeps one
case's rows: its own entries, and every row about a run or chat it links (the run, the email that started it, decisions
on its Human Tasks, its tool calls), in the case's team only; another team's case is 404.

| Kind | Read from | status | Read where |
|---|---|---|---|
| `workflow_run` | `engine_runs` | queued, running: running; waiting; succeeded: done; failed, cancelled: failed | workflows.view |
| `agent_run` | `graph_threads` not a chat, not a child thread | busy: running; interrupted: waiting; error: failed; else done | agents.view |
| `chat` | `graph_threads` with `meta.chat` | as agent_run | chat.view: one's own while chatThreadsOwnerOnly is on |
| `email` | `trigger_events` | started: done; duplicate, filtered, daily_cap, cursor_reset: skipped | workflows.view |
| `decision` | `engine_work` resume rows, `review_decisions` | done; `outcome` is the decision | reviews.view |
| `case` | `case_events` with their case: opened, a run or chat added, a note, a field changed, a case linked (a `decision` entry is left out, since the decision is its own row) | done; `outcome` is the entry's kind | cases.view |
| `tool_call` | `thread_events` tool_end (chats, agent runs); `engine_steps` whose node type calls the tool gateway (one row per attempt) | ok: done; gated: waiting; running; else failed | as the chat or agent run it is in; workflows.view for a workflow's |
| `system_workflow` | `service_events` system_workflow.updated and update_available, with the update's publish request | updated and approved: done; in review (pending, returned): waiting; rejected: skipped; update_available (a team's own version kept): waiting. `outcome` is the request's status now, or update_available; `ref` is the review while it waits, else the workflow | workflows.view in any team asked about: a shipped system workflow belongs to no team, so `teamId` is null |
| `reminder` | `service_events` task.reminder, with the run | waiting while the run still waits, else done; `outcome` is reminded; the title names the step and the hours it had waited; `ref` is the review | reviews.view |

Each row is `{id, kind, title, status, outcome, teamId, source {type, id, name}, actor {kind, id, name}, at, ref {kind,
id}}`. A channel source is the record's id: an email's mailbox (`mbx_…`, the address when the record is gone) and a
widget chat's deployment (`wd_…`); a console chat's source is its agent. A person's `actor.name` is their display name from platform-service (`GET /v1/people-names`, read once a minute); an
API key's (`key:<id>`) is its label (`GET /v1/api-key-summaries`). Workflow steps journaled before agents migration 0057 carry no node type and are not listed as tool calls.

When a mailbox refuses the stored read position (tools-service's key changed, or the cursor predates sealing), the
trigger starts reading again from now and adds a `cursor_reset` row, "Mail since the last read was skipped", to the
workflow's trigger list and to Activity. Mail that arrived between the last read and the reset is not read; a person
has to look in the mailbox for it. Test:
`tests/engine/test_email_trigger_graph.py::test_a_refused_cursor_starts_a_fresh_delta_instead_of_failing_every_poll`.

## Channels

`GET /v1/channels` (`api/routers/channel_list.py`, `store/channel_list.py`) lists each way work reaches an
agent or workflow, under the id of the record that holds it, with what it serves, a health dot and its traffic.

| Type | Record | Serves | Health | Traffic counted from |
|---|---|---|---|---|
| `email` | mailbox `mbx_…` | the live workflows whose Email received trigger names it | warn when not read for 5 minutes | `trigger_events` |
| `chat` | widget deployment `wd_…` | its agent, pinned or Latest | error with no allowed websites | `graph_threads.deployment_id` |
| `api` | platform-service API key `key_…` | the key's target, or none | error when disabled or expired, warn when expiring in under 14 days or not scoped | runs whose `created_by` and threads whose `meta.startedBy` is `key:<id>` |

`PATCH /v1/channels/{id}` is the one route that renames, pauses or resumes a channel, or changes a chat channel's
allowed websites or what it serves (a version, or Latest); `POST /v1/channels/{id}/retire` retires a chat channel, and
a retired one answers 409 `widget_retired` to any change. `POST /v1/channels` with `type: chat` connects a chat channel
(the agent pinned at its published version, on exact origins) and answers 201 with its row. `GET /v1/channels` takes
`agentId` (the channels serving that agent) and `includeRetired` (retired chat channels too, health `idle`, "Retired");
a chat row carries `embed` with the agent, the version it answers from, its origins, when it retired and its active
mint keys, and its conversations are `activity7d` and `lastActivityAt`. `POST` and `GET /v1/widget-deployments`
are deprecated aliases until the console's adapter moves; mint keys, server sessions and preview sessions stay there.

API rows come from platform-service's `GET /v1/api-key-summaries` on every list; a revoked key is not listed, and a
key changes in Settings, so `canEdit` is false and a PATCH answers 409. A scoped key starts only its target: a live run
of that workflow (on its pinned version, when it pins one) or a thread on that agent, else 403 `key_target`
(`auth.require_key_reaches`). The target comes from introspection only. A scoped key still reads what its team reads.

## Service events

`POST /v1/events` (`api/routers/service_events.py`, `api/service_events.py`, `store/service_events.py`) is how
one service makes something happen without calling another: a service token with `events:emit` reports `{name, key,
teamId, actor?, payload}`, and the tenant's handler for the event runs on that team with the payload as input. Run key
`<name>:<key>`: a repeat returns the run, a repeat after it failed starts attempt n (`<name>:<key>:n`). With `actor`,
the run's `created_by` is that person and `engine_runs.started_via` the event, so rules on who started a run read the
person and startedBy shows `via` the event. The handlers are ordinary workflows shipped in `seed/event_workflows.json`
(tool_access_request, system_extract, file_deleted_purge): each is published to a tenant, live and owned by no team,
on its first event, and from then on it is edited and published through review under the shared-workflow rule (an
admin, or whoever saved it) and run by hand by anyone who may run workflows. The handler is found by its workflow id
and must belong to no team, so a team's workflow with the same trigger, or one saved under the same id, never fires.
The approval token's `system` claim is true for a handler's runs, and tools-service applies a tool access decision
only from tool_access_request's. A service reports only the events it owns in the catalogue
(`EVENT_OWNERS`, 403 `event_not_owned`), and the event's team is the one its token names (403 `team_mismatch`).
Services write their events through `ops_store.outbox` in the same transaction as the change, and its relay delivers
them at least once. agents-service's own outbox, `agents_outbox`, holds the audit entries of publishes, schedules, and
an agent's owner, data class and whole-team knowledge grant.

## Deciding and combining in a workflow

`ops.flow.switch` has one named way out per case, each a rule set in If's language (`eq`, `gt`, `contains`,
`exists`, `empty` over any mapping); the first case whose rules hold wins and `otherwise` takes the rest. A way it does
not name cannot be wired, and a name used twice fails the definition's checks. `ops.data.combine` merges the same
fields from named sources: each field takes the first source (in `fields[].from` order, else the sources' order) with a
non-empty value, `sources` says which, and every field the sources disagree on is listed in `conflicts` with each
value; text compares without case or spacing and numbers as numbers (1,200.00 is 1200). The Email received trigger also
stores the email's text as a file named from its subject, else "Email from <sender>" (`body_file_name`, purpose
`email_body`), and passes it as `bodyFile`, so a body-only email is read through Extract from file like an attachment.
Files lists email texts only when its purpose filter asks for them (`LISTED_WHEN_ASKED` in files-service); a run or case
that used one opens it by id. uc-226 runs all of it on one workflow. When no case holds,
`otherwise` carries `tried`: each case's rule with the value it read, so a run page shows why none matched.

## Branches and the Join

A step's way out may connect to several steps, which then run together: a fork. `ops.flow.join` is where they
meet. It has the one input every step has, taking a connection from each branch, and goes on once with
`{<step id>: <that step's output>}` for each step connected to it; a step that took another way out or never ran is
null. The compiler adds a Join as a LangGraph deferred node (`node_types.py` `deferred`, `compiler.py`), so it runs
once, when no other step of the run can still run: it waits for every branch that will arrive and never for one an If
or Switch sent elsewhere, and it also waits for unrelated branches of the same run. Without a Join, a step where two
branches meet runs once per branch; `definition.advise` warns of it (`fork_without_join`) on validate and save, and a
Join reached by fewer than two steps fails validation (`join_needs_branches`). Tests: `ops_engine/tests/test_join.py`;
uc-400.

## Step output shapes

Each step declares its output by the port it leaves by, before the workflow has run: `ops_engine/shapes.py`
builds a JSON Schema per port from the type (Email received, Open case, End), the step's settings (a request's
`inputSchema`, Set's values, an agent's `outputSchema`, an AI step's answer schema) or a lookup (Extract's document type
fields; a tool's response schema, which tools-service keeps from an OpenAPI import, else infers from the example
response). A closed shape (`additionalProperties: false`) lists every key; an open one lets more arrive.
`GET /v1/workflows/definitions/{id}/versions/{version}/shapes` serves them per saved version (`api/step_shapes.py`), and
validate and save warn `unknown_output_field` where a mapping reads a field a step's closed shapes never output, and
`unknown_tool_input` where a tool step sends an input its tool does not take, which a publish then refuses.
`ops_engine/tests/test_output_shapes.py` runs every built type's executor on fake ports and holds what it writes to its
declared shape; uc-401.

`GET /v1/workflows/definitions/{id}/sample?step=<id>` is what the step sheet reads for "What it receives" and its field
picker (`api/step_sample.py`): each step that can finish before `step`, from the working copy when one is open, with each
field's label, the path a mapping stores and the value the acting team's newest succeeded run gave it, joined on the
server. Only the acting team's runs feed it (the runs list's team rule, then `visible_run`), so a shared workflow never
shows another team's values; values are masked when the team masks personal data for people and cut at
`SAMPLE_VALUE_MAX_CHARS` (500). `saved: false` means the working copy does not hold the step yet. Rights: `workflows.view`,
the same as the shapes route; there is no separate runs cell in the grid, and the runs list asks only team membership.
Tests: `tests/api/test_engine_sample.py`.

## Run workflow waiting for its children

`ops.action.workflow` with `wait` on pauses the parent until every child it started has ended, then leaves by
`done` with `{workflowId, count, children: [{index, runId, outcome, output}], counts}` in item order; a failed child is
a row with its outcome and the parent goes on. `batchSize` starts that many at once and the next as one ends.
`timeoutHours` adds a `timeout` port, taken with the children that ended collected and the rest named (`waiting` run
ids, `notStarted`). A child output over 64 KB is left out and named by its run id. The step's attempt stays `waiting`
while paused and is reused on resume (`compiler.py` `_wait_for_children`); `RunStore.settle_parents` queues a resume
keyed by the child that ended, the worker takes it only for the step the parent waits at, and the timeout is keyed
delayed work. `RunPort.children` reads the children in one query by run key prefix. The node type view adds
`outputsUnless` (`started` goes when `wait` is on); `"*"` in `optionalOutputs` means any value set. Tests:
`ops_engine/tests/test_wait_for_children.py`, `tests/engine/test_parent_wakes_on_children.py`; uc-402.

## Batches

A batch starts one workflow once per row: the rows of an uploaded spreadsheet (`origin` `upload`), or the new and
changed files of one check of a watched folder (`check`, written by `store/check_batches.write_check`). The check
trigger that writes check batches is not built yet.

| Route | What it answers |
|---|---|
| `GET /v1/workflows/{id}/batches` | The workflow's batches on the shared list contract, newest first. Each line counts its rows in the page's own query (`Batches.of_workflow`): finished, waiting (a run paused on a person or a timer), running, pending, failed and removed |
| `GET /v1/batches/{id}` | One batch and every row, failed first. A row with no run is `pending`, unless a check wrote it `removed` or `failed` (with `failureCode` and `reason`, such as a file too large); those never run. `retryable` counts failed runs, which Retry starts again; `notRetryable` counts the rest; `mayRetry` is the caller's right to retry |
| `GET /v1/watch-uses?watchIds=` | Files' question before it lists watched folders or stops one: the workflows whose Files changed trigger names each watch, with `live` when the live version does. Service only (`workflows:view`); a person is refused |

## Wait and reminders

`ops.flow.wait` pauses a run for `seconds`, or with `mode: until` until an ISO date or date and time read from
an earlier step (a date alone is midnight UTC, no offset is UTC), then goes on by `out` with `{seconds}` or `{until}`.
A date already past goes on at once without pausing; a value that is not a date leaves by `error`, a port only until
mode has, with `{error, code: not_a_date, value}`. The pause is an interrupt carrying `wakeAfterSeconds`; the worker
queues one delayed `timeout` row keyed by run, step and iteration at the first pause (`worker.py` `_waiting`), the same
wake-up Run workflow's `timeoutHours` uses, so no worker is held and a restart loses nothing.

A Human review with `remindEveryHours` queues `remind` work keyed by run, step, iteration and count, timed from the
review's `openedAt`. When it falls due and the run still waits at that review (the same interrupt id), the worker
records a `reminded` run event and the host reports `task.reminder` (`api/service_events.py` `reminders`, through
`deliver`, which `emit` also uses) with the run, workflow, step, title, count and hours waited, then queues the next;
it never resumes the graph. A decided review takes no reminder and queues none. What a reminder does next is a
workflow a team adds for the event; none is shipped, so it is recorded unhandled. Activity lists each as `reminder`.
Tests: `tests/engine/test_wait_and_reminders.py`; uc-403.

## Archiving a workflow

`POST /v1/workflows/definitions/{id}/archive` and `/restore` (`api/routers/engine.py`) set and clear `archived_at`
on every version of the workflow. An archived workflow starts no run, live, test or as a child: `RunStore.create`
refuses it under the same lock a pause takes (409 `workflow_archived`). The mailbox listener and the channel list read
live versions only when not archived, so a trigger no longer serves it. Both workflow lists leave it out unless
`status=archived` is asked for, and their status facet still counts it. Runs already started keep going, and its
versions and runs are kept; restoring brings back the version that served it, live or paused. Who may delete the
workflow (`workflows.delete`) may archive it. Tests: `tests/api/test_workflow_archive.py`; uc-252.

## A run's status

A run's status says what happened, read from where it ended and from the runs it started:

| Status | When |
|---|---|
| queued, running | Not started yet, or a step is under way |
| waiting | A step waits on a person (`waiting` names it), or its own steps reached an End while a run it started waits on a person (`waiting` is empty) |
| running, with an outcome | Its own steps reached an End while a run it started is still going |
| succeeded | It reached an End and every run it started has ended |
| failed | It reached an End whose `result` is `failed` (`error` names that End), or a step failed past its retries; runs it started keep going on their own |
| cancelled | Someone cancelled it |

An End's `result` (`succeeded` by default) is the builder's to set: an End for what went wrong is `failed`, whatever its
outcome is named. A parent settles when its last unfinished run ends, decided or cancelled
(`RunStore.settle_parents`), and up the chain to its own parent. Tests:
`tests/engine/test_start_workflow.py::test_a_parent_waits_while_a_run_it_started_waits_on_a_person_and_succeeds_when_the_last_ends`
and `::test_an_end_marked_failed_fails_the_run_and_names_where_it_ended`; uc-249 #5 to #7.
A parent's unfinished runs are found by two lookups on `(tenant_id, created_by, status)`, one for a run waiting on a
person and one for a run under way, so a parent that started hundreds of runs is not reread in full on each change
(migration 0066). The runs list reads one team's runs through `(tenant_id, team_id, created_at)` and, filtered by status,
`(tenant_id, team_id, status, created_at)`. Tests: `tests/engine/test_runs_list_indexes.py`, which asks PostgreSQL for
the list query's plan. A court order notice read below the floor goes to Check the read in the court order read workflow
(`Read one levy document`) and, approved, reaches its case
per debtor through the read's records: a read of several records has no single read's fields for the check to edit
(`tests/engine/test_levy_definitions.py::test_a_doubtful_levy_notice_checked_by_a_person_still_starts_a_levy_case_per_debtor`).

## What a person's assistant remembers

A person's memories belong to one team and reach every agent in it, unless a memory is kept to one agent.

| Part | Detail |
|---|---|
| Learning | Beside each chat turn, one call on the `memory-extract` alias reads the last six messages with the person's words marked and their ten closest saved memories by the database's full-text search, and returns candidates with a kind, a quote, a confidence and a decision: new, same, replaces or conflicts. Only a quote from the person's own words in their latest message is kept, never pasted or quoted text, and only a preference, procedure, fact or person; one decision per memory a turn touches. A card number (Luhn), an IBAN (mod 97) or a US, UK or Canadian national id is never kept, whatever the model says (`api/memory_safety.py`). 0.8 and above is used at once, 0.5 to 0.8 waits as a suggestion, below that is dropped; "remember that ..." under 300 characters is kept once with the source `asked`: the model's reading of it, whether or not its quote includes the asking words, else the words as said. Only the person's own edit has the source `person`. A turn under 20 characters, a regenerate and a test chat learn nothing, and a reply waits for the extraction at most 10 s |
| History | A change closes the old version and links the new one to it; a learned change to a memory the person confirmed or wrote is kept in conflict while the confirmed one stays in use. One memory per key is in use for a person, held by a per-person lock and a unique index |
| Recall | Up to 5 standing preferences and procedures, then the best full-text matches for the question across all of the person's memories, ranked in SQL (PostgreSQL `ts_rank`; SQL Server `CONTAINSTABLE` where it has Full-Text Search, else a word count) and again by confidence, recency and kind, until 8 memories or 600 tokens counted as characters / 4 per line. Each answer's memory ids and why each was picked are recorded in `message_memory_use`; a thread keeps ids only, so a reload reads the text from the memory, and shows it only to the memory's person: anyone else allowed to read the thread sees that something was remembered, never what |
| Taking it back | `/v1/me/memories`: forget (erased after 30 days unless taken back with `POST /{id}/undo`), undo of what a reply has saved (a replaced memory comes back), and `POST /{id}/erase`, which removes a memory and its earlier versions at once. The hourly `memory_cleanup` erases forgotten memories past their grace and suggestions unanswered after 14 days |
| Not yet | Memories are matched by words; they use no embeddings yet, though models-service serves them. The SQL Server memory tests are not in CI's SQL Server job. Team memory, the admin's memory policy and the console screens are not built. gpt-5-mini makes 7 of 8 decisions right with the code rules above, the miss asking instead of replacing ([memory decisions](experiments/memory-decisions.md)) |

## The date an agent is told

The last line of an agent's instructions names the day, for example `Today is Thursday, 31 December 2026
(America/Toronto).`

| Turn | Date and zone | Where |
|---|---|---|
| A chat message | The person's time zone, sent by the console and the chat widget as `timeZone`; a zone this install does not know counts as none, which is UTC | `api/routers/chat.py`, `graphs/common.py` (`today`) |
| A helper agent asked from a chat | The zone and send time of the turn that asked | `api/agent_calls.py`, `graphs/common.py` (`TURN_TIME`) |
| An agent step of a workflow, an agent test, a mailbox message | UTC, also when a schedule in another time zone started the workflow | `api/engine_agents.py`, `api/agent_test.py`, `graphs/common.py` (`kernel_turn`) |
| An agent step that is retried, redriven or continued after an approval | The day the step first began, so a write it repeats is the same write: not run twice, and not held for approval again | `ops_engine/ports.py` (`AgentRequest.started_at`) |

AI steps with no saved agent (classify, extract, draft), memory extraction and the agent drafter are not told the date.

## Files attached in chat

A file attached to a chat message is a Files file: the console uploads it through the upload ticket flow as a chat
attachment, and the message carries its `fil_` id. agents-service keeps no copy of it.

| Rule | Where |
|---|---|
| Each turn reads every file attached in the thread, this message's first, through files-service as the person's team, and its text from the file's reading in documents-service (OCR auto), the reading the read_file tool and a knowledge base use; its pages go to the model whole within the turn's 24,000 characters, in the attachments block | `api/chat_attachments.py` |
| The agent is told each file's name and id in an `<attachments>` data block, and the text it could read arrives as passages it cites by page, within 24,000 characters a turn (`activities/attachments.TURN_TEXT_CHARS`) | `ops_agent_kernel.context.attachments_block`, `graphs/agent_wrapper.py` |
| A file named on the message that the team does not hold is 404. A file no longer in Files, not cleared by the scan, with no text, or still being read after 20 seconds is told to the agent with the reason; for a file on this message the reply also ends with that reason in words, and with "Only part of ... was read" when the text was cut | `api/chat_attachments.py` |
| An agent searches only its own knowledge bases (decision D19): grounding reads the thread's bases, and the kernel narrows every `search_knowledge` call to them (the bases the model named among them, else all of them; none, and the call is answered without reaching the tool) and drops any `allTeamKnowledgeBases` the model sends. The agent's `allTeamKnowledgeBases` option, off by default and on for the Ops Assistant, makes the kernel set that flag itself. The tool refuses a call that names no base and does not ask for the whole team's, so a workflow step names its bases or asks on purpose. An eval case's `context.collections` is cut to the bases the agent's limits allow (`api/agent_test.py`), so a case never searches a base the agent was not given. How many passages return is each base's own setting (`chunkLimit`) unless the call gives a `limit` of 1 to 20; a call may also narrow the search to one `collection` of sources and to metadata `filters`. The tool's result carries each searched base's answer settings (`answers`), on a search of the whole team's bases too, so the kernel withholds an uncited answer as each base asks | `ops_agent_kernel/tool_runner.py` (`_own_knowledge`), `activities/knowledge.py` |
| Only a knowledge reader chooses a chat's bases: `kbIds` on `POST /v1/chat/threads` (a non-empty list) and on `PATCH /v1/chat/threads/{id}` needs `knowledge.view` in the person's team, else 403 `role_required` before any base is looked up, so the refusal names none. A chat user chats on the agent's own bases, and `GET /v1/chat/agents` gives them no `kbs` or `defaultKbIds` | `api/routers/chat.py` (`_require_choosing_kbs`, `agents`) |
| A citation of an attached file carries `fileId`, so the console opens it in Files; a knowledge passage's citation opens its knowledge item | `graphs/common.py`, `components/chat/citation-popover.tsx` |
| The conversation records no reference on the file, so the person can delete it in Files; the message keeps its name, and a later turn tells the agent it is no longer in Files | `api/chat_attachments.py` |
| Without files-service and documents-service configured, a message with attachments is 503 rather than answered without them | `routers/chat.py` |
| Files are the team's, as in Files: any member of the team may attach one by id | files-service |

Migration 0097 dropped `chat_attachments`, the table of the earlier store inside agents-service (`fl_` ids, bytes on
the agents host's disk). Those rows were not moved to files-service: their bytes were never in a store files-service
reads. A thread that named one keeps its name, and a later turn tells the agent it is no longer in Files. Proof:
`tests/api/test_chat_attachments.py`, uc-620 steps 6-11 (step 7 deletes an attached file).

## The question card

`ask_person` sends a question and 1 to 6 fields: `text`, `textarea`, `number`, `date`, `select`, `multi` or `boolean`.
Answers are text: `Yes` or `No`, `YYYY-MM-DD`, digits with an optional decimal point, and the options of a `multi` one
to a line. The route refuses a choice that was not offered and a number or date that does not read (400), naming the
field. Only the person asked answers. The line their next message sends names nobody: the one value, or
`Label: value` for each filled field, or `I don't know yet`. Who answered stays on the `question_answered` event.
Proof: `tests/api/test_ask_person.py`.

## Which document or part was meant

In a chat that has documents and a person in it, the agent holds `ask_which_one` beside `ask_person`. It sends a
question and 2 to 6 choices, each a document id and, for one part of it, a part id. The server makes each label from
the document as it reads now for the person asking, so a document that is not in the chat, one they may not read and a
part that is not there are refused to the model. The reply ends at the question, which is kept on the message
(`question`) and sent as the `question` event. A document edit, a helper agent or a workflow called in the same model
step does not run; reading tools do. A later message is
told the question and the ids of its choices.

The next message may carry `answer`, a `questionId` with a `choiceId` or a `text`. Only the person asked gives it,
once (409 `already_answered`). A choice is read again as that person: one that is gone or may no longer be read is
422 `choice_gone` and shows as `unavailable: gone`. A choice taken becomes the open document and, if it names one,
the chosen part. The other documents the question offered are refused to that reply's edits; documents it did not
name are not limited. An answer in words sets no limit. An answer cannot be sent with `selection`, `regenerate` or
`edit` (422).
Code: `graphs/which_one.py` (the kernel offers it and ends the reply, `types.Question`), `api/chat_answer.py`; proof: `tests/api/test_chat_which_one.py` and
`test_chat_which_answered.py`.

## A reply that changed a document

A reply that saved a document carries `documentChanged: true`. Such a reply is not written again, because its change
would be made twice: a `regenerate` of it, an `edit` of a message above it and its retry answer 409
`changed_document`, and "Think harder" alone after it is an ordinary message. Whether a reply saved anything is read
from Files through tools-service (`GET /v1/written-turns`), for every attempt at the same message, and is read again
at the time of the request. Only a reply that called a document write or a helper is asked about. If it cannot be read, replacing such a reply answers 503.
Code: `api/routers/chat.py`; proof: `tests/api/test_chat_changed_document.py`.

## Testing an agent and its replies

| Part | Detail |
|---|---|
| Test thread | `POST /chat/threads` with `test: true` runs the agent's newest version, draft included; with `testVersion` a saved version instead, which is how the test panel's Compare asks two versions one question. Test threads are left out of counts and memory. A helper agent or a workflow a test chat starts runs as a test too, also after an approval, a timer or a restart. |
| Reply usage | Each reply in a thread carries `usage`: model calls, tokens, cached input tokens, cost and seconds, from the model gateway's call list summed per run (`byRun` of `GET /v1/models/calls?threadId&outcome=ok`, one request a thread read, each row's `usage` read as `StepUsage`; `GatewayBudgets.totals_by_run`) and the run's start and finish. The runs list and the trace header read the same sums. A model step in the trace, and a test turn's `usage`, take `cachedInputTokens` from what the kernel's calls reported (`TokenUsage.cached_input_tokens`, journalled in the `turn` event beside its `usage`, whose fields a version without the count can read, and on each `model_call` record; a `turn` event that holds the count inside `usage` is read too; test: `tests/unit/test_turn_usage_across_versions.py`). `cachedInputTokens` is null where the count is not known: a conversation's total, a step none of whose calls reported it; 0 says the provider read nothing from its cache. The call log stores 0 for a call whose provider reported no count, so a reply can show 0 where its model step shows null. A step that resumed after a pause, an error, a deadline or a closing answer at the budget carries only the numbers of the calls made after the resume, or none, while the reply's numbers come from the call log and hold every call. A call list that answers no `byRun` leaves a reply without `usage` (tests: `tests/api/test_turns_through_models_service.py`, `tests/api/test_test_threads.py`). |
| Who may decide | Every review step pauses for a click, also in a run started by someone who may decide it. A review step's `requestedBy` names who asked for a decision when the run's starter did not (an event a service reported); they decide unless the team's two-person rule is on and they are not an Admin of the team, as the starter does. |
| Task assist | A typed task's assist is recorded pending at the pause and written beside it by its own prompt port, gated by `taskAssist` alone; a stopping worker waits for it. |

## Who answers for an agent

An agent's reply carries `governance`: its `owner`, its `sponsor` and its `dataClass`
(`api/agent_governance.py`). They are kept on the agent's row, so changing them saves no draft.

| Part | Detail |
|---|---|
| `PUT /v1/agents/{id}/governance` | Sets `owner`, `sponsor` (an email) or `dataClass`; a field left out stays, null clears it. Needs `agents.edit`. 422 `not_in_team` when the person is not an active member of the agent's team, 422 `class_below_tools` with the lowest class allowed in `details.minimum`, 503 `dependency_unavailable` when the team's people or the tools' classes cannot be read |
| A new agent | The person who creates it, also through the assistant or an MCP link, is its owner when they are an active member of its team; the team's admin is its sponsor when the team has exactly one. An agent no person creates has neither, and neither is set while the team's people cannot be read |
| Data class | The higher of the declared class and the highest its granted tools declare. Grants that declare none are listed in `notCounted`; a class nobody can tell has the status `unknown` and is never public |
| People | Names, roles and membership come from platform-service (`GET /v1/team-people`), kept a minute for reads and asked live for a write or a publish. A caller without `access.view` gets the role without the name and email. The agents list does not look people up: `name`, `role` and `inTeam` are null there |
| Publish | With the team's `ownerRequired` policy on, the check, the request and the approval refuse with `owner_missing` or `owner_left` (`api/owner_gate.py`). A policy (`owner_setting_unread`) or an owner's membership (`owner_unread`) that cannot be read is a warning in the check, holds the request for a reviewer and refuses the approval |

## An agent as a spec file

The spec routes read and save an agent as one document ([agent spec file](../../design/agents-v2/agent-spec-file.md)),
mapped onto the stored agent version, so the console's editor and a spec save read and refuse the same copy.

| Route | Answers |
|---|---|
| `GET /v1/agents/{id}/spec` | The newest version (or `?version=`) as a document, with `version` and the stored version's `digest`. The document's `governance` block (`owner`, `sponsor`, `dataClass`) is read only; its class is that of the tools in the version read |
| `PUT /v1/agents/{id}/spec` | Saves a draft from `spec`, `baseVersion` and `baseDigest`; 422 `spec_invalid` with a JSON pointer per problem, 409 `stale_base`, 503 `dependency_unavailable` when a lookup cannot answer |
| `POST /v1/agents/spec/validate` | `ok`, the problems and a summary, nothing saved |
| `POST /v1/agents/{id}/spec/diff` | The changes against the newest draft or, with `against: live`, the published version |

| Part | Detail |
|---|---|
| Mapping | `domain/agent_spec.py`: fields today's version holds (tools, knowledge, skills, guardrails, privacy, limits, memory, widgets) are written to its keys; `loop`, `agents`, `sandbox`, `hooks`, `output`, `evals`, `brief`, `promptMode` and `modelSettings.fallback` live only in the version's `specDocument` |
| Read back as written | Each field is exported as written while the stored keys still match the digest taken at the save; a console edit of that field makes the export rebuild it from the stored keys |
| Publish | Runs the spec's checks again, so a draft whose helper, skill or tool went after its save is refused (`cannot_publish`) |
| Not checked | Hook policies, the sandbox's image, sizes, egress and secrets, and the team's budget policy cap: nothing records them yet |

## Microsoft 365 mailboxes

A mailbox with `provider: graph` holds the team's own app registration: `graphTenantId`, `graphClientId`, and
`passwordSecret`, the name of the Secrets-page secret with the client secret; saving one without all three is 422
`mailbox_incomplete`. The app needs the Mail.Read and Mail.Send application permissions with an admin's consent, scoped to
the one mailbox with an application access policy
(<https://learn.microsoft.com/en-us/graph/auth-limit-mailbox-access>). The trigger reads it through tools-service like
an IMAP mailbox (Graph's delta link is the cursor, its JSON items are parsed here), and `sender: graph` replies as the
mailbox through Graph. The deployment-wide `OPS_GRAPH_*` settings stay for the operator's demo mailbox; a record's own
registration is what a team's mailbox uses.

## What differs from the specs

| Spec | Here |
|---|---|
| 14 R10–R15 sessions and turns under `/v1/chat/sessions` | The console's thread routes (`/chat/*`, also under `/v1/chat/*`) |
| 07 CD-11 AI SDK UI message stream | The console's `ChatStreamEvent` frames, which map one to one ([chat streaming](chat-streaming.md)) |
| 15 §5 resume stream after approval | A chat approval goes through Reviews' decide like every review-owned step, and the resumed reply is stored as a new assistant message the console re-fetches (`services/agents-service/src/ops_agents/api/routers/chat.py:965`) |
| A `levy-hold` child run started by the Hold decision | The hold runs as the `place_hold` step of the `levy-case` thread itself: the approval token is bound to the thread it was minted on (`services/tools-service/policy/gateway.rego`), so a child run could not present it. The `levy-intake` definition opens one `levy-case` child per matched customer instead |
| 17 §4 generated `ops_contracts` | Hand-written models mirroring `apps/console/src/lib/types/chat.ts` |

## Not built yet

| Item | State |
|---|---|
| The `ops_hitl` package for Reviews, Cases and work items | not built: agents-service serves them (`api/hitl_facade.py`) |
| Stored columns for review and run rows | not built: a list reads each thread's state and journal, a few queries per thread |
| A model-key admission check before a thread opens | not built: the `KeyAdmission` port defaults to `AdmitAll` (`services/agents-service/src/ops_agents/api/deps.py:70`); models-service still checks every call's key |
| Tenancy on the workflow registry | not built: `/v1/workflow-refs` serves every row to any tenant-scoped service token holding `workflows:view` (`services/agents-service/src/ops_agents/api/routers/workflows.py:586`) |
| Team memory, the admin's memory policy and the memory screens | not built; memory matches by words until it uses embeddings |
| A shipped handler for `task.reminder` | not built: a reminder is recorded unhandled until a team adds a workflow for it |
