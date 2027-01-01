# The API

Status: current, checked against the code on 2026-11-18. Designed and not built: the deployment pointer and environment, webhooks, review policies, editing a thread's state and a general `Idempotency-Key` header. The decided design is [workflows and agents](../design/workflows/workflows-and-agents.md).

## Decisions

| Decision | Detail |
|---|---|
| One API for chat and workflows | The families in the table below. Four calls do the work: create a thread, run it, read its state, decide a review. Workflow runs on the engine have their own `/v1/runs` calls (start, cancel, retry, events, resume a step) |
| Versions move only through the pointer | Deployments name `wf_d@production`; `POST …/pointer` moves it; rollback is the same call; running threads keep their version |
| Decide is the only door for a policy-owned pause | `POST /v1/reviews/{id}/decide` resumes it; a resume sent to `runs` answers 409. A plain question to a chat user, owned by no policy, may resume through `runs` | Chat approvals use the same door: the chat widget action calls decide. | Knowledge, tools, connections, files, sign-in and settings | Their own families; not in this page |

## Calls

"In code" counts a call that exists with the designed shape; "partial" exists under another route or with a
narrower shape; "proposed" has no code.

| Family | Call | What it does | State |
|---|---|---|---|
| Agents | `GET /v1/agents`, `POST /v1/agents` | List; create a draft | In code: registry rows (`api/agent_registry.py`); the seed agents are rows, published at their seed version. An agent may name a model alias: a publish request naming one models-service does not serve (or, without models-service, anything but the runtime's alias) answers 422 `unknown_model_alias`; an agent with none runs on the runtime's alias, and the test turn reports which it used |
| Agents | `GET /v1/agents/{id}`, `PATCH /v1/agents/{id}`, `DELETE /v1/agents/{id}` | Read; save a new draft version; delete | In code. A save never changes what is live |
| Agents | `PUT /v1/agents/{id}/governance` | Set the owner, sponsor or data class | In code (`api/agent_governance.py`). Saves no draft; 422 `not_in_team` or `class_below_tools`, 503 `dependency_unavailable` |
| Agents | `POST /v1/agents/{id}/test` | One turn of the draft, no thread kept | In code; a write tool stops at its gate and the reply carries `wouldPause` |
| Agents | `POST /v1/agents/{id}/publish-requests` | Open an `agent_publish` review for the newest draft | In code. Dev `registry_auto_approve` approves it at once: the version goes live and `agent:<id>` joins `GET /v1/graphs`. Outside dev it stays pending until `POST /v1/publish-requests/{id}/decision` |
| Agents | `GET …/versions`, `POST …/versions/{n}/restore` | History; restore into a new draft | In code |
| Agents | `DELETE /v1/agents/{id}/draft` | Drop every version newer than the live one | In code. 409 `never_published`, `no_draft`, or `review_open` while a request for the draft is pending |
| Agents | `POST /v1/agents/{id}/paused` | Stop or resume new threads | In code. The pointer moves only by publishing; a restore plus publish moves it back |
| Agents | `GET /v1/tools` | The tools an agent can be granted: published tools-service operations with module, description, access class, input schema and whether a call waits for approval | In code on agents-service, read from tools-service's `GET /v1/grantable-operations` (service token, 30 s per tenant; 503 `tools_unavailable` when it cannot answer) |
| Agents | `GET /v1/agents/{id}`, `PATCH /v1/agents/{id}` | `staleToolIds`: granted ids the tool directory no longer offers (unpublished, hidden, drifted, deleted); a save drops them, all but a tool that only loads knowledge, while a newly added id it does not offer is refused (400 `unknown_tool`). With tools-service unreachable, a read reports none stale | In code on agents-service |
| Agents | `GET /v1/model-aliases` | The chat aliases an agent may name: name, kind, clearance and prices; exactly the set a publish request accepts | In code on agents-service: models-service's chat aliases when it is configured, else the runtime's own alias by name |
| Agents | `GET /v1/prompts/variables` | The `{key}` placeholders a run fills in an agent's instructions, for the instructions editor; empty while no run passes any, since a placeholder with no value fails the turn | In code on agents-service (`routers/prompt_variables.py`) |
| Agents, Workflows | `GET /v1/publish-requests/{id}`, `POST /v1/publish-requests/{id}/decision` | Read or decide an agent or workflow publish request: approved, rejected or returned, with a reason for the last two | In code. The requester cannot decide, nor can the person who saved an agent version, unless they hold Approvals · decide in the team (Admin by default); approving publishes what the request recorded |
| Workflows | `GET /v1/workflows`, `POST /v1/workflows`, `GET`/`PATCH`/`DELETE /v1/workflows/{id}` | List; create from a template; read with live graph and draft; settings; delete | In code (`api/workflow_registry.py`). The id is the graph name for `POST /v1/threads`. dispute_email and wire_hold_review are seeded live |
| Workflows | `PUT …/draft`, `DELETE …/draft` | Save or discard the canvas graph | In code; the draft is read on `GET /v1/workflows/{id}` |
| Workflows | `POST …/validate`, `GET …/validations/latest`, `POST …/test` | Compile checks: node types, agent pins, one trigger, reachability; run once in memory with pauses approved | In code. Branch and router nodes with more than one route fail checks: no rule chooses between them yet |
| Workflows | `POST /v1/workflows/{id}/publish-requests` | Compile to a definition with digest, pin agents, open a review | In code. Agent steps copy the published agent definition into the node, so the digest pins it. Dev `registry_auto_approve` publishes at once |
| Workflows | `GET …/versions` | Version history | In code |
| Workflows | `POST …/versions/{n}/restore`, `POST …/pointer`, `POST …/status` | Restore into the draft; move the pointer; live or paused | In code. New threads start on the pointer; paused answers 409 `workflow_paused` |
| Workflows | `GET`/`PUT`/`DELETE /v1/workflows/definitions/{id}/triggers/{step}/schedule` | Read, save or clear the schedule on a trigger step; the view carries words, next runs, last outcome and reason, last run, the saver's name and an idle code | In code (`api/routers/schedules.py`). A save applies to the live version at once |
| Schedules | `GET /v1/schedules/kinds`, `GET /v1/schedules/zones`, `POST /v1/schedules/preview` | The rule kinds with their schemas; the searched, paged time zones; a rule in words with its next runs (optionally `after` an instant) | In code. An unknown rule field is refused naming it |
| Workflows | `GET /v1/workflows/{id}/runs` | Threads this workflow ran | In code, steps from each thread's run journal |
| Deployments | `POST /v1/deployments` | One row: pointer, channel, environment, settings | Partial: graph name, channel, multitask, paused, default `budget`; no pointer or environment |
| Deployments | `PATCH /v1/deployments/{id}`, `…/pause`, `…/resume` | Change settings; stop or restart new threads | Partial: `PATCH` sets `paused` only |
| Deployments | `GET /v1/deployments`, `GET …/{id}`, `DELETE …/{id}`, `GET …/traffic` | List, read, remove, traffic numbers | Proposed |
| Threads | `POST /v1/threads` | Find or create by `externalKey`; store the version the pointer names | In code, with an optional `budget` (`maxCalls`, `maxTokens`, `maxCost`) that falls back to the deployment's; 429 `key_budget_exhausted` when the caller's key is over its budget (the port admits every key today) |
| Threads | `GET /v1/threads` | List with filters | Partial: `graph` filter only |
| Threads | `POST /v1/threads/{id}/runs/stream` | Run with input or resume; stream events; a conversation's turn | In code, without `multitask` (a busy thread answers 409); a review- or approval-owned interrupt answers 409 `resume_via_review`. On an agent's thread `input` takes `message`, `kb_ids` and `time_zone` (and `agent_id` on the shared `agent_wrapper` graph); any other field answers 422 `input_not_accepted`. A conversation takes `message` (a chat message, as `/chat/threads/{id}/messages` takes it; `input` answers 409 `chat_needs_message`, and `message` on any other thread 422) or `resume` with `budget` (its spent budget continued or raised, by the chat's rules: owner or `chat.manage` continues, `chat.manage` raises, without reading the conversation). Its frames are `chat.<type>` envelopes, each a row of the thread's event log first (`ChatFrame`, `chat_frames.py`); `GET …/runs/{run}/events?after=<seq>` on a conversation sends its chat frames after that seq, and a repeated `runId` replays them |
| Threads | `POST /v1/threads/{id}/runs` | Run without streaming | Proposed (`GET` on this path returns the run journal) |
| Threads | `GET /v1/threads/{id}/state` | Status, values, pending interrupt, next node, version, digest, SLA | In code, plus `cost` (`calls`, `inputTokens`, `outputTokens`, `cost`, summed from usage rows) and `budget` (`maxCalls`, `maxTokens`, `maxCost`) |
| Threads | `PATCH /v1/threads/{id}/state` | Edit state while waiting, journaled | Proposed |
| Threads | `GET /v1/threads/{id}/history` | Every step with inputs and outputs by reference | Partial: `GET /v1/threads/{id}/runs` lists runs and node sequences |
| Threads | `GET …/runs/{runId}/events?after=seq` | Re-attach from the stored event log | In code: SSE of the stored events in the designed shape, `seq` above `after`; `follow=false` returns what is stored and closes |
| Threads | `POST /v1/threads/{id}/runs/{run_id}/cancel` | Stops a running reply before its next step | In code (`routers/graphs.py`, `api/turn_stop.py`); an engine run cancels at `POST /v1/runs/{run_id}/cancel` |
| Threads | `POST /v1/threads/{id}/route-to-people` | Hand remaining steps to people | In code for definition workflows; a code graph answers 409 `not_routable` ([durability-failure-and-audit.md](durability-failure-and-audit.md#side-effect-classes)) |
| Threads | `POST /v1/threads/{id}/migrate` | Move a waiting thread to a newer version | In code |
| Threads | `GET`, `PATCH`, `DELETE /v1/threads/{id}`, `POST /v1/threads/bulk-update`, `bulk-delete`, `…/settings`, `…/connectors` | Read a conversation; title, pin, archive, hand-over; hide | Built (`routers/conversations.py`): each calls the chat handler, which reads under `chat.view` (404 otherwise, so the owner-only cap holds) and then checks `chat.edit` or `chat.delete`. A thread that is not a conversation is 404 on every change route; `GET` answers its ThreadView. `POST /v1/threads` takes `chat` (a conversation's start) or `graph`, and `GET /v1/threads?conversation=true` is the chat list (search, filters, facets, `recent`) |
| Threads | `PATCH /v1/threads/{id}/messages/{mid}` | Thumbs and a note | Built: `chat.edit`; stored as a `feedback` thread event, latest wins, and answered 204, as hiding a conversation is. The chat's pickers are `GET /v1/chat-targets/options` (paged) and `…/connectors`, and `GET`/`PUT /v1/default-agent`, each `chat.run` in the team (a key is refused). Sending a message and answering a spent budget are `POST /v1/threads/{id}/runs/stream` with `message` or `resume.budget`; the console still sends both on `/chat/threads/{id}/messages` and `…/budget` |
| Reviews | `POST /v1/reviews/{id}/decide` | Approve, reject or answer, with reason and step-up | Partial: `POST /reviews/{threadId}/decision` records the decision, then resumes; it is the only way to resume a review-owned step; it mints the approval token itself and emits `decided`|
| Reviews | `GET /v1/reviews`, `GET /v1/reviews/{id}` | The queue; one item with its evidence | Partial: `GET /reviews`, `GET /reviews/{threadId}`, on the console's contract |
| Reviews | `POST /v1/reviews/assign`, `POST /v1/reviews/bulk-decide` | Assign; decide many, one token each | Partial: `POST /reviews/assign`, `POST /reviews/bulk-decision` |
| Reviews | `GET /v1/review-policies` | Read pinned policies | Proposed |
| Streams | `GET /v1/events` | SSE of thread events for the caller's team, `after=seq` | In code: SSE per caller team, lifecycle types (`started`, `waiting`, `waiting_review`, `decided`, `finished`, `failed`) as `thread.<type>`; the SSE `id` is the position for `after` |
| Webhooks | `POST`, `GET /v1/webhooks`, `DELETE …/{id}`, `POST …/{id}/test` | Standard Webhooks signing, retried 72 hours, at least once | Proposed |

## Routes in code that are not in the design

| Route | Service | Why it exists |
|---|---|---|
| `/chat/*` and `/v1/chat/*` (13 routes) | The console chat, as a facade over the thread calls: a conversation is an `agent_wrapper` thread, a message is a leased run streamed as `ChatStreamEvent`, an approval is decided through `POST /reviews/{id}/decision`, and messages are rebuilt from run inputs and `thread_events`. Its own tables are dropped by migration 0017. Marked for removal under console strategy rule 6: it exists only until the chat page speaks the thread calls through the SDK | The console chat, on its own tables, calling the kernel directly. Moves onto the thread calls when chat runs as the `agent_wrapper` graph |
| `POST /v1/threads/{id}/approvals` | agents-service | Records an approver for the exact call the thread waits on and mints the token once enough approvers exist; the decide path calls it. It runs the same decider check as decide: a reviewer of the thread's team, the asker only if they hold Approvals · decide in the team (Admin by default), and only the asker for a question put to the person (row E50) |
| `POST /v1/threads:route-to-people` | agents-service | Routes every open thread of one workflow version to people |
| `POST /v1/auth/step-up`, `POST /v1/auth/step-up/sso` | agents-service | Dev sign-in's step-up, served only with `OPS_AUTH_MODE=dev`; platform sign-in uses platform-service's route of the same name: re-checks the password (and code) and returns a signed step-up token for the caller, valid five minutes ([identity-and-tenancy.md](identity-and-tenancy.md#approval-and-step-up-token-facts)) |
| `/runs/*`, `/reviews/*` (10 routes) | agents-service | The console's Cases and Reviews contract served from runtime threads (`api/hitl_facade.py`) until the `ops_hitl` package takes them; rows arrive pre-joined with state, journal, SLA and decisions |
| `POST /v1/threads/{id}/events` | agents-service | `customer_reply`: restarts the SLA clock |
| `POST`, `GET /v1/threads/{id}/inbox` | agents-service | Queued channel input for a busy thread ([channels-and-deployments.md](channels-and-deployments.md)) |
| `POST /v1/calls`, `POST /v1/fences` | tools-service | A tool call through policy; raising the fence at takeover |
| `GET /health`, `GET /health/background` | every service | Liveness, and the state of its background processes |

## Request conventions

| Convention | Rule | In code |
|---|---|---|
| Envelope | `{success: true, data}` or `{success: false, error: {code, message, status, requestId, details?}}` | Yes, `ops_agents/api/envelope.py` |
| OpenAPI | Every operation of every service has an operationId `<tag>_<handler>` from one function (`ops_service_kit.http.operation_id`), a resource tag, the error envelope on every status, and a typed success response. Each service commits its document as `services/<service>/openapi.json`, and the SDKs are generated from them | In code for all eight services. Each service's `make openapi-check` (the shared gate, `ops_service_kit.openapi`) fails on drift, a repeated or missing id, a name that is not `<tag>_<handler>` (FastAPI's default, such as `delete_file_v1_files_file_id_delete`), a bare request body, or an untyped route off `openapi-untyped.txt`. The API tests validate every response against the document (`tests/contract.py`). The chat facade is left out |
| Who may call it | Every operation carries `x-ops-public`: `sdk` (generated into the SDKs and CLI), `tool` (offered to agents as a platform tool), `both`, or `internal` (takes a service token; in neither) | In code: `ops_service_kit.http.mark_public` sets it when the document is built, `internal` for a route that depends on the service-token dependency and `sdk` otherwise; a route may set its own value through `openapi_extra`. The gate fails a missing or unknown value |
| Errors | 400 `validation_failed`, 401 `unauthorized`, 403 `forbidden`, 404 `not_found`, 409 conflicts by code, 422 `step_up_required` or `approval_token_required`, 429 `key_budget_exhausted`, 500 `internal` | Yes |
| Conflict codes | `run_active` (with owner, runId, ageSeconds), `run_waiting`, `run_not_waiting`, `not_waiting`, `node_missing`, `deployment_paused`, `nothing_to_approve`, `already_decided` (a different decision on a decided review), `approval_changed` (a decision or approval naming a step that is no longer the latest), `digest_mismatch` (the pinned version's stored digest no longer matches), `no_sla_waiting` (a customer reply to a thread with no SLA step waiting), `not_routable`; tools-service `lease_superseded`, `write_in_progress` | Yes |
| Idempotency | Every write takes a key kept in our own dedupe table. A repeated `runId` replays the stored events instead of running again; a repeated `externalKey` returns the existing thread; a repeated tool write returns the first result | Run id and external key: yes. A general `Idempotency-Key` header: proposed |
| Paging | The shared list contract: every list route takes `page`, `pageSize`, `search`, `sortBy`, `sortOrder`, `ids` and repeatable filters, and answers `{data, pagination, facets}`; see [Lists and errors](#lists-and-errors) | In code: `ops_service_kit.listing.ListQuery` with `ops_store.listing.list_page` (rows in a table) or `ops_service_kit.http.page_rows` (rows a service holds in memory, such as plugin templates). `scripts/check_list_routes.py` fails a list route that answers every row unless `list-routes-allowlist.txt` names it with a reason (29 bounded, 20 owed). Pickers use `/options` pages with a cursor |
| Team | From identity, never from a parameter | In code: `X-Team-Id` only picks among the verified identity's teams (`packages/ops_identity/src/ops_identity/resolve.py`); dev mode alone trusts the header ([identity-and-tenancy.md](identity-and-tenancy.md)) |
| Auth on service calls | Bearer service token with `area:action` scopes on the public routes; workload identity in a deployment | In code: each service signs Ed25519 service tokens with its own key and scopes (`packages/ops_identity/src/ops_identity/service_keys.py`); dev uses one shared dev key. Workload identity is designed |

## Lists and errors

This section is the reference the SDK guides link to.

### List requests

| Query key | Meaning |
|---|---|
| `page` | 1-based page number, default 1 |
| `pageSize` | Rows per page: the install default is 20 (`OPS_PAGE_SIZE_DEFAULT`) and the largest is 50 (`OPS_PAGE_SIZE_MAX`); a larger value is answered at 50 |
| `search` | Text matched by the list's own search columns |
| `sortBy`, `sortOrder` | A column the list declares sortable, and `asc` or `desc` (default `desc`); rows with equal values keep a fixed order by id, so a page never repeats or skips a row. A list declares only the columns its console table sorts by, each with an index (`deploy/database/tests/test_indexes.py`); any other `sortBy` is ignored and the list keeps its default order |
| `ids` | Repeated; at most 1000. Answers exactly those rows, whatever `search` says; used by pickers and labels |
| any other key | A filter of that list, repeated once per value: `?status=open&status=held` keeps either |

### List replies

A list answers the envelope with a page in `data`:

```json
{"success": true, "data": {"data": [{"id": "agt_1"}], "pagination": {"page": 1, "pageSize": 20, "total": 1,
  "totalPages": 1, "hasNext": false, "hasPrev": false}, "facets": {"status": {"live": 1}}}}
```

`facets` counts the rows per value of each filter, with the search and the other filters applied. Some lists add a
field beside the three (`canCreate`, `labels`, `byKey`); each service's OpenAPI document names it. A caller that needs
every row follows `pagination.hasNext` and asks for 50 a page. In the console, a table reads a list through the data table's server mode, a picker through `EntityPicker` or `SearchSelect` over an `/options` source, and any other list (a gallery, a document's pieces) through `useServerList` (`apps/console/src/hooks/server-list.ts`); `check-standards` fails a list searched in the browser. Old parameter and reply names are gone, with no aliases:
[api-changes.md](migration/api-changes.md) lists each route's change.

### Error replies

Every refusal has the same body and the HTTP status of its `error.status`:

```json
{"success": false, "error": {"code": "validation_failed", "message": "page must be at least 1", "status": 400,
  "requestId": "req_..."}}
```

| Field | Meaning |
|---|---|
| `code` | Stable text a caller branches on; the codes are in the Errors and Conflict codes rows above |
| `message` | For a person to read |
| `status` | The HTTP status |
| `requestId` | Quote it to support |
| `details` | Extra data for some codes; absent otherwise |

## Event schema

Every stream, webhook and adapter uses one thread event. Receivers dedupe on `id`.

| Field | Designed | In code |
|---|---|---|
| Shape | `{id, seq, type, threadId, runId, node, at, data}` | Designed shape in `thread_events` and the read routes; `runs/stream` still sends `{event, runId, seq, node?, data?}`; its removal is not scheduled |
| `seq` | Rises by one per thread | Per thread in the log; per run in the old stream |
| Types | `started`, `node`, `text`, `tool_call`, `citation`, `widget`, `waiting`, `waiting_review`, `decided`, `finished`, `failed`, `cancelled` | `started`, `node`, `tool_call`, `text`, `waiting`, `waiting_review`, `approved` (one person's answer to a review that still waits: for another person, or to be sent when `unsent` is true), `decided`, `finished`, `failed`, plus custom node events |
| Storage | An event log written as events happen, read by re-attach and webhooks | `thread_events` (migration 0015), written as events happen on PostgreSQL (one INSERT…SELECT each) and at run end on SQLite; `graph_runs.events` is still written at run end |
| Transport | SSE (`sse-starlette`), ping every 15 s | Yes |

Stream re-attach and first-byte timing cannot be tested with an in-process ASGI transport, which buffers the whole
response ([chat-turn-latency](../services/agents-service/experiments/chat-turn-latency.md)); use a real server.
