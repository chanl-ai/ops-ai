# Workflow runner

Status: agreed design, 2026-10-16. The runner is built on LangGraph, made resilient with a step
journal, a Postgres queue and worker processes. Node types and instances, the catalogue, and the runner options
weighed with their sources: [workflow nodes](../design/workflows/workflow-nodes.md). This page replaces the 2026-10-15 proposal.

## 1 What the runner is, and what it is not

The runner executes published workflow definitions: node instances of registered types joined by ports. It is a
predictable machine. Intelligence enters only through nodes: an agent node runs a kernel turn, an AI node runs one model
call against a schema, and the runner records what each returned.

It is not the chat system. A conversation with an agent runs on the agent's own graph and never on the runner. An agent
can call a workflow as a tool, and a workflow can contain an agent node; both cross the boundary in section 2.

## 2 The split from agents

| Package or service | Owns | Imports |
|---|---|---|
| `packages/ops_engine` | Type registry, v2 compiler to LangGraph, node wrapper, journal, queue claim, worker loop | LangGraph, `ops_store`, `ops_service_kit`, `ops_agent_kernel` (its `KnowledgePort`), `ops_checkpointer` (its fence error); never `ops_agents` |
| `services/agents-service` | Agents, chat, the kernel, the adapters below, the worker process host | `ops_engine` |
| tools-service | Tool registry and the gateway every tool call passes | none of the above |

The engine reaches everything outside it through ports, so it can move to its own service by moving the package:

| Port | Called by | Provided today by |
|---|---|---|
| `AgentPort.turn(request) -> result` | Agent node | the kernel in agents-service; `request.output_schema`, `result.output` |
| `ToolPort.call(operation, input, key, generation, token)`, `.find(key)`, `.mint(run, call, approval)` | Call a tool, Send message; reconciling a write by key; the token for a reviewed write, minted at the call | tools-service `POST /v1/calls` and `GET /v1/executions?key=`; recorded review approvals |
| `ReviewPort.open(...)`, decision arrives as a resume | Human review | the Reviews facade |
| `FilesPort.parse(file_ids)` | Parse | the files library |
| `KnowledgePort.search(query, kb_ids, k)` | Answer from knowledge | the kernel's existing knowledge port (`ops_agent_kernel/ports.py`), backed by kb-service |
| `TimerPort.set / cancel` | Human review SLA, Wait | the timers table |
| `RunPort.start(workflow, inputs, mode)` | Start workflow | the engine itself, through the queue |
| `LeasePort.acquire / heartbeat / release` | The worker, per claimed run | the thread lease and its generation (`thread_leases`) |
| `EventPort.append(run, team, type, node, data, generation)` | The worker | `thread_events`, fenced by the lease generation |
| `StepHooks.after_step(run, node, status)` | The node wrapper, once a step's row is finished | nothing in production; the dev-only crash fault of uc-081 |

`check_standards` lists `ops_engine` in its layer order after `ops_checkpointer` and before `ops_agents`, and refuses an import of `ops_agents` from `ops_engine`, so the split is enforced, not described.

## 3 How a definition runs

| Definition element | LangGraph form |
|---|---|
| State | One channel per node instance holding a small envelope `{port, stepId, iteration, out}`; outputs over 8 KB are meant to live in the journal with a reference in the envelope (not built yet: outputs are held whole) |
| Out ports | Conditional edges reading the envelope's port; an unconnected out port fails publish |
| Fork and Join | A port connected to several steps runs them together; `ops.flow.join` is a LangGraph deferred node, so it runs once, after every branch that can still arrive, with each branch's output by step id (null for one an If or Switch sent elsewhere). A step two branches meet at without a Join runs once per branch, and validate warns |
| Loop | Planned: `Send` per item into a body subgraph, then a join |
| Start workflow | Starts a child run per item, keyed by run, step, iteration and item, so a retry starts none twice. Without wait it goes on by `started` once they commit. With wait it pauses on an interrupt; each child's end queues a resume naming that pause (`RunStore.settle_parents`), the step reads the children's states in one query, starts the next batch, and goes on by `done` with every outcome and output in item order (outputs read once, then), or by `timeout` after `timeoutHours` |
| Wait | Pauses on an interrupt for `seconds`, or until a date read from a step (a past date goes on at once, one that is not a date leaves by `error`); the worker queues one delayed wake keyed by run, step and iteration, so no worker is held |
| Human review | Opens the review (upsert on run, node, iteration), then one `interrupt`; the chosen option is the port. A deadline (`slaHours`, `onTimeout: expire`) and reminders (`remindEveryHours`) are delayed work on the same pause ([human in the loop](human-in-the-loop.md)) |
| Agent | Calls `AgentPort.turn` with ids derived from run, node and iteration, so tool keys repeat on a re-run; output checked against the node's schema. With the `agents_v2` install flag on, the turn runs with the agent's own loop (off, the default loop, as in 1.1.0): a plan its builder wants reviewed pauses the run as a review holding the plan, Approve runs the turn again with the plan kept and Reject takes the error port with the reason; any other pause takes the error port without a retry ([loop kinds](../design/agents-v2/automatic-mode-and-loop-kinds.md#questions-and-plan-reviews)). The pass after a decision runs once: a failure in it ends the step as a recorded error |

### Personal data in a run

A run's data stays real, so a later step (a Send) gets the real address an earlier step found. Masking is where people
read: the run page (`GET /v1/workflows/runs/{id}`) and its event stream mask every input, output, error and decision
value when the team's `aiStepsMaskPersonalData` is on, the default (`routers/engine.py` `_values_masked`). An
Agent step and an AI step store real values whatever the agent's `redactPii` says; `redactPii` masks the agent's chats.
Review and task views show real values, because reviewers verify them.

### AI steps

Classify, Summarise, Extract from text and Draft run one model call each (`ops_engine.ai_steps.run`), and run only for a
team with `aiSteps` on, checked when the workflow is saved and again at each step. The same answer is available outside
a workflow at `POST /v1/ai-steps/{step}` (`workflows.run` in the team; the text is bounded by
`ai_step_max_text_chars`). Both read a named document type's fields through `ai_steps.resolve_fields`, as the run's team
or the caller's.

### A run's status

A parent run waits on the runs its steps started, and an End's `result` setting can mark a run failed. The full rules are in the table under "A run's status" in [agents-service overview](../services/agents-service/overview.md).

## 4 Resilience

Every node runs inside one wrapper. A node whose step row is recorded or pinned returns that output and runs nothing.
A dangling write is reconciled by its key, never attempted twice.

| Effects class | Attempts | On crash mid-node |
|---|---|---|
| none | 3 | Runs again; deterministic |
| read | 3, waits up to 5 s and 30 s | New attempt row |
| model | 2; a gateway that is away gets the later passes too | New attempt; the model ledger replays recorded responses by step id and request hash |
| write | 3, only when the gateway proves the write never ran, each under a new key; otherwise a reconciliation read | Found by key means done; absent means the error port |
| human | not retried | The upsert finds the same review |

Runs keep `durability="sync"` because the fence must refuse a stale owner before its next step. Leases and fencing are
unchanged. Checkpoints are deleted when a run ends; the journal is the record the console reads. Only a failure whose
kind is retryable in `ops_contracts.errors.CODES` is tried again, at the step and at the pass; a non-retryable kind
fails at once. A refused or lost connection, to a service or to the run's own database in the middle of a step, is such
an outage. A step whose service or model gateway stays away past its own tries leaves the run to its later passes, and
takes its error port only on the last one (`OUTAGES`, `ops_engine/compiler.py`). An outside app that a tool reports as
unreachable is the step's result: after the step's tries it takes the error port. Every wait takes at least half its
span, the rest is random (`WAIT_FIXED`), and it is never shorter than the error's retry-after, so the passes last
through an outage of a minute. A step's attempts also stop at its total duration (900 s by default), whichever runs out
first. A run gets four passes (waits up to 5, 30 and 120 s); one whose passes are used pauses as Stuck with its last
error, and Retry continues it from its last recorded step. Redrive sends a Failed or Stuck run on from its failed step
on its pinned version ([redrive and dead letters](durability-failure-and-audit.md#redrive-and-dead-letters)). A busy
lease, a shutdown or a deploy gives the claim back without using an attempt, and the heartbeat keeps renewing through a
database blip, so a long tool call is not reclaimed as lost (`ops_engine/worker.py`). Tests:
`packages/ops_engine/tests/test_retry_classes.py`, `services/agents-service/tests/engine/test_retry_accounting.py`.

A write a person approved and that never reached its system is sent again under the same approval: the approval is found
by the step, whichever try asks (`first_try`, `ops_engine/journal.py`), and still covers only the input approved. Past
`approval_renewal_max_age_seconds` it is not sent again on that approval: the step waits as a review of the same call,
decided by whom its review step lets decide (the rule and what it leaves out:
[approval expiry](durability-failure-and-audit.md#approval-expiry)).

A step that waits takes one answer. `RunStore.answer` writes the approval, the answer's work row and the end of the wait in
one transaction that holds the run's row, so of two different answers the first stands and the other gets
`already_decided`, and a slow request never touches the wait of a later step. An answer accepted after the time limit fell
due, and before a worker took it, is the one the run goes on with. Tests:
`services/agents-service/tests/engine/test_answers_kept.py`, `test_approved_write_sent_again.py`,
`test_connection_lost_in_a_step.py`, `test_worker_lost_after_a_wait.py`.

A failed run's `error` is a sentence for people that names the step (`plain_failure`, `ops_engine/compiler.py`); the
exception's text is kept on the failed step's row and in the run's `failed` event as `detail`. A review that cannot
open, because the write it approves reads nothing from the run, is a failed step like any other. Test:
`services/agents-service/tests/engine/test_step_failure_message.py`.

### One error model

Every failure is recorded once, as `ops_contracts.errors.RunError` (`packages/contracts/src/ops_contracts/errors.py`):
a kind, a stable code, the builder's `message`, a `userMessage` safe for a customer, `retryable`, `retryAfterSeconds`,
the step and attempt, and a trace id. `CODES` in that file is the only table of codes, kinds and whether a retry helps.
The worker stores the record on `engine_runs.failure` beside `error` (agents migration 0124); the run route returns it
as `failure`; a run that failed before 0124 reads as `internal_error`, or `stuck` when it is Stuck.

| Kind | Means | Retryable |
|---|---|---|
| `input` | What was sent cannot run as it is (a step's own refusal is `input_invalid`) | No |
| `refused` | A rule said no (`forbidden`, `budget_reached`, `ended_as_failure`) | No, except `team_at_capacity` and `sign_in_needed` |
| `upstream` | An app, tool or model failed (`tool_failed`, `model_rate_limited`) | Yes, except `write_uncertain` |
| `timeout` | A clock ran out (`step_too_long`, `queued_too_long`) | `step_too_long`, `reply_too_long` and `heartbeat_lost` |
| `internal` | Our fault (`stuck`, `internal_error`) | By Retry or a redrive only |

| Reader | What they get |
|---|---|
| Run page | The failure heading by kind, the message, the step, the attempt and whether retrying helps |
| Chat and widget | An error frame with `kind` and `retryable`; a failure with no code streams its `userMessage`, never the exception |
| Python and TypeScript SDKs | `runs.wait(id, check=True)` raises `RunFailed` with the fields above; HTTP errors keep their classes and gain `.kind` |
| CLI | One line, `failed · upstream/tool_failed at "Find customer" · attempt 3 of 3 · retryable`, and an exit status per kind: input 2, refused 3, upstream 4, timeout 5, internal 6 |

## 5 Scale

| Concern | Design |
|---|---|
| Runs leave the request | `POST /v1/runs` writes the run and a start row in one transaction and returns 202 |
| Run input | Every start path (API, start form, hosted form, batch row, agent tool call, Start workflow step, service event, email) writes its run through `ops_engine.starts.start`, which holds the input to the trigger's `inputSchema`: the rules are under "Run input" below. A refusal is 422 `invalid_input` with `details.path` and `details.reason`. An Email received trigger declares no input schema, because the service builds its envelope. The write itself, `ops_engine.store.new_runs.write_run`, may be imported by `ops_engine.starts` alone: the import contract `runs-written-by-the-start-entry` (`.importlinter`, run by `uv run lint-imports`) fails on any other importer, and `packages/ops_engine/tests/test_run_entry.py` fails on an insert into the runs table anywhere else |
| Queue | `engine_work`: start, resume (review decision, timer, child end, sweeper), retry, cancel; claimed through `ops_store.dialect.claim` (SKIP LOCKED on PostgreSQL, READPAST on SQL Server), then the thread lease |
| Fairness | Each row carries its run's `team_id`, a `priority` and a `concurrency_key` (the team when unset); agents migration 0125. With `OPS_ENGINE_TEAM_CAP` set, a key with that many live claims is skipped, so one team at its cap never holds back another; a team's chat replies and its runs are counted apart, each up to the cap. Among the rest the highest priority goes first, then the oldest: chat replies, then runs, then batch rows. A key holding half of a worker's places is passed over while another key has a row to take, and a worker of 3 places or more that runs no batch row takes one before another run, so batches keep moving; that place gives way to a waiting chat reply and to the half-a-worker rule. Batches start their rows a team at a time in turn. Only live claims count: a run waiting for a person, an event or a timer takes no slot. The last check runs under a lock on the key, so the cap is exact (`ops_engine/store/work.py`). `rate_key` is stored for the per-account and per-model-key limits that follow; nothing reads it yet |
| Run reconciler | Reads open runs 500 at a time by id, so no statement passes SQL Server's 2,100 parameters (`ops_engine/store/reconciler.py`) |
| Workers | N processes, each running several runs; sweeper and timer poller live here |
| Tenancy | Each claimed run gets a tenant-scoped saver; per-tenant running cap; 429 with retry-after past the queued limit |
| Stream | Workers append to `thread_events`; the console re-attaches with `after=seq` |

### Run input

A start whose run key already has a run is answered with that run before its input is read, so a retried request or an event delivered twice meets the first run whatever it carries. Otherwise a run's input is held to its trigger's `inputSchema` by `ops_engine.starts.typed_values`, in this order. A hosted
form, a batch file and a start form call the same function before they write anything else. The tests are
`packages/ops_engine/tests/test_start_value_types.py`.

| Step | Rule |
|---|---|
| 1 Schema | The schema must be JSON Schema (draft 2020-12). One that is not answers 422 `input_schema_invalid` and starts nothing; the save check `input_schema_invalid` keeps a new one from being saved |
| 2 Finite numbers | A number that is infinity or not a number, at any depth (JSON `1e999` is read as infinity), is refused with 422 `invalid_input` naming the top-level field: no JSON column stores it. This step also runs when the trigger declares no schema |
| 3 Defaults | A field sent empty takes the schema's `default` |
| 4 Required | A required field is refused when it is absent, `null`, `""`, text of only spaces, tabs or line breaks, `[]` or `{}`. `0` and `false` are values |
| 5 Empty optional fields | An optional field sent `null`, or sent blank where it takes no text, is left out of the input |
| 6 Text read as its type | See the table below. Only text is converted; a JSON number is never turned into text and `true` is never a number |
| 7 JSON Schema | Everything else in the schema (`enum`, `minimum`, nested `required`, `items`) is checked as written. The first failure answers 422 `invalid_input` with `details.path` (the property, dotted below the top level) and `details.reason` |

| Declared type | Text that is read | Stored as | Refused (422 naming the field) |
|---|---|---|---|
| `number` | An optional sign, the digits 0-9, and an optional decimal point with digits on both sides. Spaces, tabs and line breaks around it are dropped: `" 12 "`, `"12\n"`, `"12.50"`, `"-0.5"` | `12`, `12.5`, `-0.5` | An exponent (`"1e3"`), a thousands separator (`"1,200"`), digits of another script, `"nan"`, more than 40 characters |
| `integer` | As `number`, with no fraction or a fraction of zeros: `"12"`, `"12.0"`. JSON `12.0` is taken the same way, also where the field may be empty (`["integer", "null"]`) | `12` | `"12.5"`, JSON `12.5` |
| `boolean` | `true` or `false` in any case, with spaces, tabs and line breaks around it dropped: `"TRUE"`, `" false "` | `true`, `false` | `"yes"`, `"1"`, JSON `1` |
| `string` | Kept exactly as sent, with its spaces, tabs and line breaks: `"01234"` stays `"01234"` | the text | A JSON number or boolean |

A field with no declared type, or one that also allows `string`, is never converted. `opsai runs start --input k=v` sends
text and relies on these rules; `--input` given JSON keeps the JSON's own types.

## 6 What the console shows

| Feature | Source |
|---|---|
| Run list and run detail | `engine_runs` and `engine_steps`: each node's input, output, port, attempts, errors, duration |
| Run detail `children` | The runs this run's steps started, from each step's `runs` output, each with its status and outcome now (`started_runs`, `api/routers/engine.py:976`) |
| Run detail `files` | Every file id found at any depth in the run's input, once each in order, with the name the upload gave (`files_in`, `api/routers/engine.py:954`) |
| Test run with pinned data | Pins written as step rows before the run, honoured only in test mode |
| Retry a step, run from a node | A retry row; a new run with earlier steps copied as pins |
| Replay check | Walks the definition with recorded outputs; must reproduce the recorded path |
| Migrate a paused run | Allowed when the waiting node exists in the target version |

## 7 Versioning

Each run pins its definition version and digest; each node instance pins its type version; each work row carries the
engine build, and a worker claims only its own build's rows. An archived workflow (`archived_at` on every version) starts no run of any mode and leaves the lists; runs already started finish on their pinned version. Definitions with `schemaVersion: 1` keep compiling on the
v1 compiler until no open thread pins one.

## 8 Proof

| Use case | Proves | Fails when |
|---|---|---|
| uc-081 | Basic nodes run through the queue; a worker killed after the tool step leaves the tool called once | the recorded-output lookup is removed |
| uc-082 | Court order intake in the new types: loop, agent nodes, cases started in continue mode, spam and unknown senders handled | an exit node is unreachable |
| uc-083 | Pins, retry, run from a node, replay check; 200 concurrent runs on two workers | the replay check accepts an edited output |
| uc-084 | An agent node inside a workflow; an agent finds a workflow with tool search and runs it | the workflow is not in the tool directory |
