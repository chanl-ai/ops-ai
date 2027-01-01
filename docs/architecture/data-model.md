# Ops AI data model

Status: current, checked against the code on 2026-11-18. Every table Ops AI keeps, by the service that owns it.

Every table Ops AI keeps, grouped by the service that owns it, with its keys, its links and whether it is in code today. It is the companion to the [Ops AI architecture](enterprise-architecture.md) page, whose service map and database sections it expands.

Ops AI is pre-release. Status labels describe the code at the date in the status line; planned tables and their columns are proposals.

- **built**: in code and a migration today
- **planned**: designed, no code yet; dashed in the diagrams
- **partial (moving)**: in code today, moving to another service; blue in the diagrams
- **retiring**: in code today, removed when its replacement lands; listed in the tables only

## How to read the diagrams

<!-- site: cards -->
- **Notation**: PK primary key, FK key of another table, UK unique. `||--o{` one to many; `||--o|` one to at most one; `|o--o{` optional parent. Each box shows the key columns and the columns that explain the table; the full columns are in each service's migrations.
- **Columns every table has**: `tenant_id` on every table, which the store layer adds to every query. `team_id` on every team-owned record, pointing at the team in identity. Both are left out of the diagrams to save space.
- **Links across services**: Each service owns its tables and reads only its own. A link to another service's record is a stored key value, checked by that service's API. Foreign key constraints exist only inside one service.

> [!NOTE]
> **Why one section per service.** Each service owns its tables, so grouping by owner shows which service a change lands in, and answers the question a risk review asks of every table: which component can read this data.

## Identity and teams

Owned by `platform-service` partial

Tenants, the people in them, the teams they belong to and the role each person holds in each team. API keys belong to a team. Every other table in Ops AI carries the `tenant_id` and, for team-owned records, the `team_id` defined here.

> [!NOTE]
> **Why.** Access is granted per team, so the team is the unit every other service checks. Keeping identity in one service, the only one that issues tokens, means a change to who may do what happens in one place and every service sees it on the next token.

```mermaid
erDiagram
  tenants ||--o{ teams : has
  tenants ||--o{ users : has
  teams ||--o{ members : has
  users |o--o{ members : "joins as"
  users ||--o{ sessions : opens
  teams ||--o{ api_keys : owns
  users ||--o{ api_keys : creates
  teams |o--o{ audit_entries : records
  tenants {
    string id PK
    string name
    string status "active, suspended"
    json allowed_domains
  }
  teams {
    string id PK
    string tenant_id FK
    string name
    string scope "all, owned"
    json owner_groups
  }
  users {
    string id PK
    string tenant_id FK
    string email UK "unique per tenant"
    string status
  }
  members {
    string id PK
    string team_id FK
    string user_id FK "empty while invited"
    string email UK "unique per team"
    string role "admin, builder, approver, viewer, chat_user"
    string status "active, invited, removed"
  }
  api_keys {
    string id PK
    string team_id FK
    string prefix UK
    string secret_hash
    json scopes "read, write"
    string created_by FK
    string expires_at
  }
  sessions {
    string id PK
    string user_id FK
    string refresh_hash UK
    string prev_refresh_hash
    string rotated_at
    string expires_at
    string revoked_at
  }
  audit_entries {
    string id PK
    string team_id FK
    string actor
    string action
    string target_kind
    string target_id
    string request_id
  }
```

| Table | Holds | Status |
|---|---|---|
| `tenants` | An organisation using the platform, with the email domains allowed to sign in | built |
| `teams` | A group that owns agents, workflows, tools and knowledge | built |
| `users` | A person in a tenant | built |
| `members` | A person's role in one team; also holds pending invites. An invitation to an email that already has an account is accepted only by that person, signed in as themselves; the check runs inside the same transaction as the acceptance, and the unique email per organisation refuses a second account made at the same moment | built |
| `api_keys` | A team's key for system access, stored as a hash with read or write scope | built |
| `sessions` | A signed-in browser session, its refresh token hash and the one it replaced (accepted for a short window after the rotation) | built |
| `audit_entries` | Who did what, to which record, with the request id | built |

## Agents and runs

Owned by `agents-service` partial

An agent is versioned; each version is what a publish review approved. Every use of an agent, from a chat message to a background job, is a run on a thread. A thread keeps the conversation, its events, its checkpoints and the lease that says which process is running it.

> [!NOTE]
> **Why.** Each run stores the settings it actually used (`effective_settings`), because callers may choose a model, temperature, tools or knowledge within the agent's limits. The agent version alone then no longer says what a run did, and the stored settings make every answer explainable. Overrides set on a thread apply to every run in it; a run may narrow them further.

```mermaid
erDiagram
  registry_agents ||--o{ registry_agent_versions : versions
  registry_agents ||--o{ registry_publish_requests : "publish requests"
  registry_agents ||--o{ agent_runs : runs
  registry_agents ||--o{ agent_jobs : has
  agent_jobs ||--o{ agent_runs : starts
  graph_threads ||--o{ agent_runs : holds
  agent_runs ||--o{ agent_runs : "parent of"
  agent_runs ||--o{ agent_run_queue : "queued as"
  graph_threads ||--o{ thread_events : records
  graph_threads ||--o{ thread_inbox : buffers
  graph_threads ||--o| thread_leases : "leased by"
  graph_threads ||--o{ ops_checkpoints : saves
  ops_checkpoints ||--o{ ops_checkpoint_writes : "pending writes"
  registry_skills ||--o{ registry_skill_versions : versions
  registry_guardrails ||--o{ registry_guardrail_versions : versions
  registry_widgets ||--o{ registry_widget_versions : versions
  registry_agents ||--o{ widget_deployments : "served to pages"
  graph_threads ||--o| chat_search : "search text"
  registry_agent_versions {
    string agent_id PK
    int version PK
    json spec "includes limits, guardrail switches, optional caps"
  }
  agent_runs {
    string id PK
    string agent_id FK
    int agent_version
    string thread_id FK
    string job_id FK
    string parent_run_id FK
    string idempotency_key UK
    string mode "stream, wait, background"
    string status
    string reason
    json effective_settings
    json budget
    json usage
  }
  agent_jobs {
    string id PK
    string agent_id FK
    string binding_id "trigger binding"
    string state
    json goal
    json report_schema
    json budget
  }
  graph_threads {
    string id PK
    string external_key UK
    string status
    json overrides
    string origin "planned"
    string owner_team "planned"
  }
  chat_search {
    string thread_id PK
    string team_id
    string title
    string preview
    string questions
  }
  registry_widgets {
    string id PK
    string team_id
    string name
    int version
    int published_version
  }
  registry_widget_versions {
    string widget_id PK
    int version PK
    json content
    string digest
  }
  widget_deployments {
    string id PK
    string team_id
    string agent_id FK
    int agent_version
    json origins "exact origins allowed"
    bool paused
    string created_by
  }
  thread_leases {
    string thread_id PK
    string owner
    string run_id
    int generation
    string expires_at
  }
  class agent_runs,agent_run_queue,agent_jobs planned
  class registry_publish_requests moving
```

| Table | Holds | Status |
|---|---|---|
| `registry_agents, registry_agent_versions` | An agent and its immutable versions. A version carries the limits a caller may override within, the on or off switch of each pinned guardrail and optional call caps per turn and per conversation. An empty per-turn model-call cap means 50, and an empty per-conversation cap means 200 model calls and a cost of 5.00. The agent row, not a version, names its owner, its sponsor and the class of data a builder declared; each is empty until set | built |
| `registry_publish_requests` | A request to publish a version, decided by a second person. Moves to the reviews package | partial (moving) |
| `registry_skills, registry_skill_versions` | Versioned procedures an agent loads when a request matches. A skill records who created it, once, so the right to delete it does not pass to whoever saved a draft last | built |
| `agent_skill_pins` | The skills each agent's newest version pins, one row per agent and skill with the pinned version and the agent's team, written in the transaction that saves the version (0113). The skills list counts pins from it and a skill's delete guard reads it; a published version older than the newest is read from its spec | built |
| `tool_catalog` | This service's copy of tools-service's tool modules, one row per module of the tenant with its name, title, app, `owner_team` (null: workspace-level, every team reads it), status, version, revision and deleted flag (`ops_store.copies`, 0116). Kept by `tool.module.*` events on `POST /v1/events` and the hourly `tool_catalog_resync` of `GET /v1/tool-catalog`; a delete stays as a tombstone | built, not yet read by `/v1/tools` |
| `tool_catalog_operations` | The served operations of each `tool_catalog` module (id, name, access, requires approval, enabled), rewritten in the transaction that applies the module event the module row holds (0116) | built, not yet read by `/v1/tools` |
| `tool_team_state` | One team's grant of a module it does not own (`approval:<module id>`): the operations it covers by name and when it ends, team policy, kept by `tool.team_state.changed` and the resync (0116) | built, not yet read by `/v1/tools` |
| `api_key_copies` | This service's copy of platform-service's API keys for the Channels list: name, prefix (the key's public id part), status, target, created, last-used and expiry times, revision and deleted flag, team policy (`ops_store.copies`, 0118); never the secret or its hash. Kept by the worker's `api_key_copy_resync` of `GET /v1/api-key-summaries` every minute and by `api_key.changed` on `POST /v1/platform-events`, which platform-service does not send yet | built, read by `GET /v1/channels` |
| `registry_guardrails, registry_guardrail_versions` | Versioned checks on the question and the answer | built |
| `graph_threads` | A conversation or job thread, with the overrides set for the thread. Its origin and owning team are planned `ix_graph_threads_team_updated` (tenant_id, team_id, updated_at) serves a team's thread list (0071). | partial |
| `chat_search` | A thread's title, agent, last reply and questions as plain columns, so search works on every supported database | built |
| `registry_widgets, registry_widget_versions` | Widget templates an agent may show in chat, saved as versions and published through a review. The newest name is kept on the widget so a list searches and pages in the database | built |
| `widget_deployments` | A chat widget served to pages on other origins: the agent and published version it is pinned to, the exact origins allowed, a paused flag and the team its conversations belong to. Sessions are signed tokens that expire after 15 minutes and are not stored | built |
| `graph_versions` | The compiled graph a thread runs on | built |
| `thread_events` | The event stream of a thread: messages, tool calls, approvals `ix_thread_events_tenant_team_position` (tenant_id, team_id, position) serves the team event poll; it replaced `ix_thread_events_team_position`, which led with the team id alone (0071). | built |
| `thread_inbox` | Messages that arrive while a run is busy, delivered in order | built |
| `thread_leases` | Which process runs the thread now, with a generation number that fences out a stopped process | built |
| `ops_checkpoints, ops_checkpoint_writes, ops_checkpoint_fences` | Run state after each step, so a run resumes from its last step after a crash. Gain run and step columns `ix_ops_checkpoints_run` (tenant_id, team_id, (metadata->>'run_id')) serves the delete by run (migration 0071); like these tables it is raw SQL with no metadata until the checkpointer's SQL Server rewrite, so the diagram and the golden DDL do not show it. | built |
| `agent_runs` | One run of an agent: mode, status and reason, settings used, budget and usage | planned |
| `agent_run_queue` | Background runs waiting for a worker | planned |
| `agent_jobs` | A goal, a trigger and a budget; the agent works over many turns and ends with a report | planned |
| `graph_runs` | The current run record, replaced by agent_runs | retiring |

## Workflows and steps

Owned by `workflows engine (served by agents-service today)` built

A workflow definition is immutable once published and identified by workflow, version and digest. A run walks it step by step; every step attempt is a row in the journal, and the work queue hands steps to workers.

> [!NOTE]
> **Why.** The journal and the work queue are what let a workflow survive a crash without repeating a write: a restarted run reads which steps finished and reconciles each write by its key. Only the workflows engine writes these tables. Each journal row records the hash of the node pack that ran it, so every step can be traced to the exact code.

```mermaid
erDiagram
  engine_definitions ||--o{ engine_runs : "version runs"
  engine_runs ||--o{ engine_steps : journals
  engine_runs ||--o{ engine_work : "queued as"
  engine_runs ||--o{ workflow_timers : waits
  installed_packs ||--o{ node_types : provides
  engine_definitions {
    string tenant_id PK
    string workflow_id PK
    int version PK
    string digest UK
    string stage "draft, live, paused, superseded"
    json definition
  }
  engine_runs {
    string id PK
    string run_key UK
    string status
    string outcome
  }
  engine_steps {
    string run_id PK
    string node_id PK
    int iteration PK
    int attempt PK
    string key "reconcile key"
    string effects
    string pack_hash
    string output_ref
  }
  engine_work {
    string id PK
    string dedupe_key UK
    string status
    string claimed_by
    float lease_expires_at
  }
  workflow_timers {
    string id PK
    string run_id FK
    string due_at
    string fired_at
  }
  installed_packs {
    string id PK
    string version
    string hash
  }
  node_types {
    string type PK
    string pack_id FK
    json schema
  }
  class workflow_timers,installed_packs,node_types planned
```

| Table | Holds | Status |
|---|---|---|
| `run_batches, run_batch_rows` | A batch of top-level runs of one workflow: the rows of an uploaded spreadsheet (`origin` `upload`), or the new and changed files of one check of a watched folder (`check`, naming its watch and check time; `file_id` is null and `file_name` holds the label). A row's `item_key` is `<batch>:<row>` for a spreadsheet and a digest of the file and version for a check; `ux_run_batch_rows_item` (tenant, workflow, item key) guarantees one row per file version per workflow, so two collectors of one check or two overlapping checks never write a version twice. A row is `pending`, then `started`; a file removed at the source or too large is written `removed` or `failed` with `failure_code` and `reason`, and never started. A check's batch, rows and the trigger's `poll_cursors` row commit in one transaction, the cursor moved by compare-and-set (`store/check_batches.write_check`; agents 20261125_1000) | built (store); the trigger that writes check batches is not built |
| `engine_definitions` | Workflow definitions by version. Each version has a stage: draft, live, paused or superseded. A draft goes live when its publish review is approved. `archived_at` and `archived_by` are set on every version of an archived workflow, which starts no run (migration 0070) `ix_engine_definitions_live` (tenant_id, workflow_id) WHERE stage = 'live', on PostgreSQL and SQL Server alike, serves service event listeners and the mailbox listener (0071). `mailbox` is the address the version's Email received trigger names (`definitions.watched_mailbox`, filled for every version by 0118), so the Channels list joins a mailbox to the live workflows that read it. | built |
| `engine_runs` | One run of a workflow version, with status and outcome. A run another run's step started has `created_by` = `run:<parent id>`, which is how a parent finds the runs it waits on. Indexes: `ix_engine_runs_parent_status` (tenant_id, created_by, status) finds a parent's unfinished runs, `ix_engine_runs_team_created` (tenant_id, team_id, created_at) and `ix_engine_runs_team_status_created` (tenant_id, team_id, status, created_at) serve the runs list (migrations 0065 and 0066; 0066 replaced `ix_engine_runs_created_by`) `ix_engine_runs_workflow_created` (tenant_id, workflow_id, created_at) serves the runs list filtered by one workflow (migration 0071). | built |
| `engine_steps` | The step journal: one row per node, iteration and attempt. Gains pack id, version, hash and an output reference | built |
| `engine_work` | The work queue, claimed by workers under a lease Indexes: `ix_engine_work_due` (status, build, available_at) and `ix_engine_work_lease` (status, build, lease_expires_at), one per branch of the claim: due queued work, and claimed work whose lease lapsed (0071). | built |
| `workflow_timers` | Waits and deadlines inside a workflow run | planned |
| `installed_packs` | Node packs installed at deploy time from the allowlist, pinned by hash | planned |
| `node_types` | The node types each pack provides, written at start-up | planned |
| `task_types` | A Human Task type: the screen a review step or `POST /v1/tasks` names by id. Seeded types have no team; a team's own type is edited by that team. Holds the newest version and the published version, and where a copy came from. Row level security by tenant (migration 0063) | built |
| `task_type_versions` | Each saved version of a task type as a JSON record. A published version never changes, so a task keeps the screen it opened with (migration 0063) | built |
| `case_types` | The fields a case shows and their order, per tenant: a seeded type (owned by no team, copied to change) or a team's own, with its newest and newest published version (migration 0069) | built |
| `case_type_versions` | Each saved version of a case type: its fields, each with a key, label and type (the extraction field types, file or link). A case pins the published version it opened with (migration 0069) | built |
| `task_assists` | What task assist wrote for a typed task when its step paused, one row per review step (`step_id` = run:node:iteration). A second write for the same step is refused, so a task costs one model call (migration 0064) | built |
| `registry_workflows, registry_workflow_versions, registry_validations` | The first workflow registry, replaced by engine_definitions | retiring |
| `deployments, channel_messages, channel_cursors` | The first mailbox channel, replaced by trigger bindings. A deployment records the team that owns it, so only a builder or administrator of that team can create, pause or poll it; deployments made before this existed have no owner team, and no permission cell covers them | retiring |

Today these tables are migrated with agents-service; they move to the workflows engine's own migration chain.

## Reviews, triggers and work items

Owned by `reviews (ops_hitl) and triggers (ops_triggers)` partial

Reviews and triggers serve agents and workflows alike. A review is opened by any producer and resumed by its key; a decision mints an approval for that exact input. A trigger binding starts an agent job or a workflow run from a schedule, a webhook, an email or a poll. A work item is one entry in the shared work list.

> [!NOTE]
> **Why.** These tables belong to packages that neither agents nor workflows own, so a deployment with only one of them keeps reviews and triggers. `reviews.resume_key` and `work_items.subject_id` point at a run by its key, because the run lives in another service's tables.

```mermaid
erDiagram
  reviews ||--o{ review_decisions : decided
  reviews ||--o{ review_approvals : approved
  reviews ||--o{ timers : "SLA timer"
  trigger_bindings ||--o{ trigger_events : receives
  trigger_bindings ||--o| poll_cursors : polls
  reviews {
    string id PK
    string producer UK
    string resume_key UK
    string state
    json options
    json policy
  }
  review_decisions {
    string decision_id PK
    string review_id FK "keyed by thread today"
    string decision
    string reason
    string decided_by
  }
  review_approvals {
    string review_id FK "keyed by thread today"
    string approver
    string input_hash
    string approved_at
  }
  timers {
    string timer_id PK
    string review_id FK "keyed by thread today"
    string kind
    string due_at
    string fired_at
  }
  work_items {
    string id PK
    string producer UK
    string kind UK
    string subject_id UK
    string state
    string waiting_on
  }
  trigger_bindings {
    string id PK
    string target_kind "agent job, workflow"
    string target_id
    string adapter "schedule, webhook, email, poll"
    string thread_policy
    int daily_cap
  }
  trigger_events {
    string id PK
    string binding_id FK
    string dedupe_key UK
  }
  poll_cursors {
    string binding_id PK
    string cursor
  }
  class reviews,work_items,trigger_bindings,trigger_events,poll_cursors planned
  class review_decisions,review_approvals,timers moving
```

| Table | Holds | Status |
|---|---|---|
| `reviews` | One open review: who produced it, how to resume it, the options and the approval policy | planned |
| `review_decisions` | Each decision on a review. Exists in agents-service today and moves, keyed to the review | partial (moving) |
| `review_approvals` | Each person's approval of a call's exact input, and their answer to the review it belongs to. Moves, keyed to the review | partial (moving) |
| `timers` | SLA timers that fire each outcome once. Moves with reviews | partial (moving) |
| `cases` | A case in agents-service. `fields` (JSON, nullable) keeps what an Open case or Add to case step read or worked out, by name (migration 0062); `type_id` and `type_version` name the case type version it was opened with (migration 0069) | built |
| `work_items` | One entry in the shared work list for agents and workflows | planned |
| `trigger_bindings` | What starts which agent job or workflow, with a daily cap | planned |
| `trigger_events` | Each arrival, with a dedupe key so a repeat starts nothing new | planned |
| `poll_cursors` | Where a polling trigger last read up to | planned |
| `agents_outbox` | The audit entry of each schedule save and clear, written with the change and relayed to platform-service's audit log | built |
| `workflow_schedules` | One saved schedule per workflow and trigger step, outside the workflow's versions: the rule, who changed it (id and name as saved), and the schedule clock's slot state (`rule_digest`, `last_slot_at`, `last_outcome`, `last_run_id`, `seen_at`). Row security by team, as the other team tables; the schedule clock reads every team tenant-wide | built |

## Tools and the data gateway

Owned by `tools-service` built

A tool module is one business system, imported from an OpenAPI description or an MCP server. It has operations, versions, a security review and approvals, and the hosts it may reach. Every call through the gateway is logged and fenced.

> [!NOTE]
> **Why.** Credentials, limits and the call log sit with the gateway, the only process that calls business systems. Agent workers hold no credentials, and a risk review of tool access examines one service's tables.

```mermaid
erDiagram
  tool_modules ||--o{ module_operations : has
  tool_modules ||--o{ module_versions : versions
  tool_modules ||--o{ security_reviews : reviewed
  tool_modules ||--o{ module_approvals : approved
  tool_modules ||--o{ module_egress_hosts : reaches
  tool_modules {
    string id PK
    string name
    string type
    string status
    string endpoint
    string data_classification
  }
  module_operations {
    string tool_id FK
    string name
    string access "read, write"
    bool requires_approval
    float amount_max
    int rate_limit_per_min
    json response_schema "first success response, from OpenAPI"
  }
  gateway_calls {
    string id PK
    string tool
    string input_hash
    string idempotency_key
    string decision
    string outcome
    string approval_token_id
    string channel "api, mcp"
    string client_name "an MCP client's own name"
  }
  tool_secrets {
    string name PK
    string ciphertext
    int version
    string rotated_at
    json teams "empty means every team"
    string connection_id "set on a connection's secret part"
  }
  tool_modules }o--o| connections : "signs in through"
  connections ||--o{ connection_tokens : holds
  module_operations ||--o{ operation_mocks : "answers in test"
  connections {
    string id PK
    string app_id "plugin:<id>, or a custom app's first account"
    bool sandbox "the account a test run uses"
    string auth_kind
    string team_id
    json settings "baseUrl binds every credential"
    json secrets "field to tool_secrets name"
    int revision
  }
  operation_mocks {
    string operation
    int status
    int delay_ms
    bool timeout
    bool is_default
  }
```

| Table | Holds | Status |
|---|---|---|
| `tool_modules` | A connected business system | built |
| `module_operations, module_versions` | Its operations and their versions, each with an approval policy. An operation imported from OpenAPI keeps the JSON Schema of its first success response, so a workflow step shows its output fields before it runs | built |
| `module_approvals` | Which workflows may call which operations of a module until when. A module's review before publish is a publish request in agents-service's Reviews, decided by the Security team for a security change and by the module's team otherwise; `module_versions` keeps the request's id, who decided and the reason (tools 0019, 0020) | built |
| `module_egress_hosts, egress_hosts, egress_ranges, egress_audit` | The hosts and address ranges a module may reach, and each check made | built |
| `gateway_calls, gateway_fences` | Every call with its verified caller and outcome, the kind of run (test or live) and the account it used, the route that took it (the API or MCP) and the name an MCP client gives itself, reconciled by key; fences reject stale approvals | built |
| `connections, app_credentials, connection_audit` | An app's accounts, one row each: how the platform signs in to one system, its credentials bound to the system's address, and whether it is a sandbox account (which test runs use); a team's own OAuth client, kept once; secret parts are rows of `tool_secrets` | built |
| `app_cards` | Each team's app cards (plugins, accounts and built-in apps) as rows, so the Connected apps list pages, searches and sorts in SQL. Rebuilt from the plugins, bindings and accounts when the team's stamp differs from the install's; held to its team by the database (0084) | built |
| `tool_discoveries, tool_discovery_operations` | What a discovery found in a source, kept 24 hours for the person who asked and the module it is for, so the add-module picker pages and searches it in SQL. Each operation's name, description, access, method, path, group and input only, never its headers; a new discovery deletes the team's expired ones; held to its team by the database | built |
| `connection_tokens, oauth_states` | Encrypted OAuth tokens, stored against the rotation they replaced, and sign-ins in progress | built |
| `operation_mocks` | An operation's mock answers in test, which a test call gets before anything is sent | built |
| `tool_secrets, secret_audit` | Encrypted credentials and every read of them. Each secret also lists the teams whose modules may read it; none means every team | built |
| `operation_rate_windows` | Rate and amount limits held in the database, so they apply across every gateway process | built |

## Models and the AI gateway

Owned by `models-service` partial

Aliases such as `gpt-5.5` map to a provider connection and a model id. Gateway keys belong to an identity (an agent, a workflow, a person or a purpose), each with a budget and rotation. Every call is logged.

> [!NOTE]
> **Why.** Provider credentials and spend sit with one service, so changing a provider or capping a team's spend is a change in one place, and every model call is metered the same way.

```mermaid
erDiagram
  provider_connections ||--o{ model_aliases : serves
  model_keys ||--o{ model_call_log : records
  provider_connections {
    string id PK
    string tenant_id "the account; unique with name"
    string name
    string type
    string base_url
    string key_ref "credential name in the secrets store"
  }
  model_aliases {
    string tenant_id PK
    string name PK
    int version PK
    string provider_id FK
    string model_id
    string kind "chat, embedding"
    string status
  }
  model_keys {
    string id PK "agent, workflow, user or purpose"
    float budget
    float spent
    int rate_limit_per_minute
    string secret_hash UK
    string previous_secret_hash UK
  }
  model_call_log {
    string id PK
    string key_id FK
    string alias
    int input_tokens
    int cached_input_tokens "read from the provider's cache, within input_tokens"
    int cache_write_tokens "written to it, within input_tokens"
    int output_tokens
    float cost
    string outcome
    string run_id
  }
```

| Table | Holds | Status |
|---|---|---|
| `provider_connections` | An account's model provider endpoint and the name of its credential, held to its tenant | built |
| `model_aliases` | An account's versioned aliases with prices and the data sensitivity each is cleared for, held to the account by the database | built |
| `model_keys` | Gateway keys per identity, with budget, rate limit and rotation | built |
| `model_call_log` | Metadata for every call: alias, tokens (with the input read from and written to the provider's cache), cost, latency, outcome | built |

## Knowledge and files

Owned by `kb-service and files-service` partial

A knowledge base groups sources; a source yields items, each item has versions, and each version is split into chunks that answers cite by page and section. Files hold document metadata; the bytes sit in object storage. The files service is built to its first slice plus storage settings: an admin chooses a local folder, S3 or Azure Blob for each kind of file, with a test before every save. The file list, with its search, filters and counts, and bulk delete are built. The retention and clean-up jobs, resumable large uploads, setting retention from the console and virus scanning (off for now) are planned.

> [!NOTE]
> **Why.** Versioned items let an answer cite the exact text it used, even after the source changes. Keeping file bytes in the enterprise's object store and only metadata in the database keeps the database small and lets retention and legal hold follow the storage the enterprise already governs.

```mermaid
erDiagram
  kb_bases ||--o{ kb_base_sources : includes
  kb_sources ||--o{ kb_base_sources : "included in"
  kb_sources ||--o{ kb_items : yields
  kb_items ||--o{ kb_item_versions : versions
  kb_item_versions ||--o{ kb_chunks : "split into"
  kb_sources ||--o{ kb_runs : syncs
  kb_bases ||--o| kb_retired_bases : "leaves, when deleted"
  files ||--o{ file_versions : versions
  files ||--o{ file_references : "used by"
  files ||--o{ file_legal_holds : "held by"
  files ||--o| file_blobs : "dedupe, per team"
  files ||--o{ file_idempotency : "created under"
  kb_bases {
    string tenant_id PK
    string id PK
    string team_id
    string name UK
    json retrieval
    string documents_source_id "files read into fields"
  }
  kb_sources {
    string tenant_id PK
    string id PK
    string team_id
    string type
    json file_ids "ids in files"
    json file_names
  }
  kb_retired_bases {
    string tenant_id PK
    string id PK
    string name
    string retired_by
  }
  files {
    string id PK
    string tenant_id
    string team
    string name
    string mime
    int size
    string digest
    string purpose
    string status
    string scan_status
    string retention_class_id
    string storage_key "files.manage only"
  }
  file_versions {
    string file_id PK
    int version PK
    string digest
    string storage_key
    bool current
  }
  file_references {
    string file_id PK
    string ref_type PK
    string ref_id PK
    string owner_service
    string blocked
  }
  file_legal_holds {
    string id PK
    string file_id FK
    string placed_by
    string released_at
  }
  file_blobs {
    string tenant_id PK
    string team PK
    string digest PK
    string file_id
  }
  file_idempotency {
    string tenant_id PK
    string key_hash PK
    string request_hash
    string file_id
  }
  storage_settings {
    string tenant_id PK
    int version
    text document "targets, limits, retention"
    string updated_by
  }
  storage_credentials {
    string tenant_id PK
    string name PK
    string kind
    text sealed "AES-256-GCM, never returned"
  }
  storage_settings_audit {
    int id PK
    string tenant_id
    string action
    string subject
    string actor
  }
```

| Table | Holds | Status |
|---|---|---|
| `kb_bases, kb_sources, kb_base_sources` | Knowledge bases and the sources each includes; a base keeps the id of the source its files read into fields go to (`documents_source_id`, kb 0009) | built |
| `kb_items, kb_item_versions, kb_chunks` | Documents, their versions and the passages retrieval returns | built |
| `kb_changes, kb_runs` | What changed on each sync, and each sync run | built |
| `kb_retired_bases` | The id of a deleted knowledge base, so a search that names it skips it and an agent keeps its other bases | built |
| `kb_units, kb_unit_vectors, kb_unit_words` | What is searched: each passage's units, a unit's vector, and a unit's words, which search reads on SQL Server | built |
| `kb_jobs` | Queued and running syncs, rebuilds and clean-ups | built |
| `kb_unanswered` | Questions a base could not answer and answers marked wrong, masked, with a count and no asker | built |
| `kb_item_flags` | A person's note that a document is outdated or needs a check | built |
| `files` | One row per file: type, digest, purpose, scan result, sensitivity, retention class and storage location. The storage location is shown only to people who hold `files.manage` in the file's team, which Admin and Builder do. The file list searches name, uploader and digest, filters by upload date, purpose, scan result and sensitivity, and counts each view (quarantined, under legal hold, unused for 30 days, expiring within 30 days) and each filter value with grouped queries, so no page counts rows it did not load | built |
| `file_blobs` | One row per digest in a team, so two uploads of the same bytes share one stored file, even when they finish together | built |
| `file_versions, file_references, file_legal_holds` | Each version is its own stored object; a reference blocks deletion; a legal hold keeps its history after release | built |
| `file_idempotency` | The key of an upload request, so a retried upload returns the first file | built |
| `file_watches, file_watch_events` | A team's watched folders (the picked places, the place the last check stopped, a check lease) and what each check found, numbered by the lease holder. A failed event's `code` is `too_large` or `fetch_failed`, so a reader tells a file no retry brings in from one the next check may fetch; a watch's `refused_sizes` holds the size and version tag each file was refused at, so a file too large is one failed event per version, not one per full listing (files 20261125_0900) | built |
| `storage_settings` | One versioned document per organisation: where each kind of file is stored, its limits and retention class, and how long a download link lasts. A save names the version it was made from, so two admins cannot overwrite each other | built |
| `storage_credentials` | A storage credential by name, sealed with AES-256-GCM and never shown again; the settings document refers to it by name | built |
| `storage_settings_audit` | One row for every settings save and every credential set or deletion, written with the change; a credential is named and never valued | built |
| `written_items` | One row per written document, deck or sheet, beside its `files` row of the same id, which has no stored object: `files.maker_id` is the maker's sign-in id | built |
| `written_units` | The parts of an item, each as it read from one save to another, so an earlier version can be read back | built |
| `written_versions` | One row per version people see: who wrote it, the chat and reply it came from when it was made, and each changed part before and after | built |
| `written_saves` | One row per save, to find two writers of one part and to answer a save sent again; removed after 7 days | built |
| `written_threads` | The number a chat gives each item it made, counted per maker | built |
| `written_brands` | A team's brand, one row per saved version; the newest is the one in force | built |
| `written_templates` | What a team's people start a document from, one row per template: its parts, look, facts to fill in and passages to choose, and the first page the list draws. `seed_version` names the release's text a row came from and is empty once a person changed it, so the seed never writes over a team's change. It names no source document, no file and no fact's value; `created_by` is who added it | planned |
| `written_made` | Which file was made from which version of an item (its downloads) | built |

### Draft decision: where a written document's words are kept

Status: draft, not decided. The first choice is what is built.

A written document, deck or sheet is kept as database rows, one for each part and version, and its `files` row has no stored object. Every other file's bytes sit in the object storage an admin chose. The question is whether unfinished documents are an exception.

| | A. Rows in the database (built) | B. A stored object for each save, in the team's chosen storage |
|---|---|---|
| What a save writes | The changed parts | The whole document, up to 2 MB |
| Growth | The changed parts of each version | The document's size for each version |
| Two writers of different parts | Both stay | The second reads, composes and writes again |
| Undo and compare | Read the rows that changed | Load two copies and compare them |
| A customer who requires all content in their own storage | Not met for unfinished documents | Met |
| Retention and legal hold | Must be applied to the rows; not built, nor is deleting a document | Follows the storage the enterprise already governs, once built for documents |
| Database size | Grows with the text | Holds only metadata |
| Work to change | None | The save, history and Undo are written again, and documents already saved are moved |

Under either choice, a file made from a document (a download) goes to the team's storage. If A is chosen, the storage settings page says that written documents are kept in the database until they are downloaded.

## Documents

Owned by `documents-service` built

The documents service reads a file into checked fields, each tied to where it is printed. It never holds the bytes: it reads them through the files client and keeps the file's id and digest. A document type has immutable versions holding its fields, layout templates, checks across fields, date order and whether reads may show the model the page image. A read is an extraction; a person's correction keeps the original beside it and reports `extraction.corrected` through the outbox. Its columns, routes and sequences: [documents design](../services/documents-service/design.md).

> [!NOTE]
> **Why.** A version that never changes lets a workflow pin what it reads with, and lets a test run say which version scored what. Keeping the layout per file digest means the same bytes are parsed once, however many times they are read.

```mermaid
erDiagram
  documents_readings ||--o{ extractions : "read once per file digest"
  document_types ||--|{ document_type_versions : has
  document_types ||--o{ document_type_samples : "is tested on"
  document_type_versions ||--o{ document_type_tests : "is tested by"
  document_type_versions |o--o{ extractions : "reads with"
  extractions ||--o{ extraction_corrections : "is corrected by"
  extraction_corrections ||--o| documents_outbox : reports
  document_types ||--o{ document_type_examples : "is taught by"
  extractions ||--o{ document_type_examples : teaches
  documents_readings {
    string tenant_id PK
    string team PK
    string file_digest PK
    string reader_version PK
    string settings_key PK
    string status
    json facts
  }
  extractions {
    string id PK
    string team
    string file_id "id in files"
    string type_id
    string status
    json result "fields, boxes, path, imageCalls"
    string key_hash UK
    int input_tokens
    string layout_fingerprint
  }
  extraction_corrections {
    int id PK
    string extraction_id FK
    string field
    text original
    text corrected
    string corrected_by
  }
  document_types {
    string id PK
    string team
    string name UK
    int latest_version
  }
  document_type_versions {
    string type_id PK
    int version PK
    json fields "keyField and rules"
    json templates
    json checks
    string date_order
    bool page_images
  }
  document_type_samples {
    string id PK
    string type_id FK
    string file_id
    json expected
  }
  document_type_tests {
    string id PK
    string type_id FK
    int version
    string status
    json result
  }
  document_type_examples {
    string id PK
    string team
    string type_id FK
    string extraction_id FK
    string field
    text line "as printed; masked when shown"
    text value
    int record
  }
  documents_outbox {
    string id PK
    string name "extraction.corrected"
    float next_at
    float sent_at
  }
```

| Table | Holds | Status |
|---|---|---|
| `documents_readings` | One file's reading per team, digest, reader version and OCR settings, with its pages (`documents_reading_pages`, each with how often its picture was refused for a reason that passes, so that page alone is described again) and the files holding the bytes (`documents_reading_files`); layouts are drawn from it | built |
| `extractions` | Each read: the fields with their boxes, the path (template or model), image calls, measured tokens and, for a model read, its layout fingerprint for template offers. Unique on the idempotency key | built |
| `extraction_corrections` | A person's correction of one field, with the original value and confidence kept | built |
| `document_types, document_type_versions` | A team's document types and their immutable versions: fields with rules and key fields, templates, checks, date order, page images | built |
| `document_type_samples, document_type_tests` | Files with the values a version should read, and priced test runs against them | built |
| `document_type_tries, document_type_try_files` | A person's try of an unpublished version: the draft, and per file the values it read | built |
| `document_type_examples` | What corrections teach a type: the field, the line its value was printed on and the corrected value, one per read and field, per team. Later reads are given the newest few; a field keeps its newest 10, and a deleted file's examples go with its reads. People see the line and value masked as their team masks personal data | built |
| `documents_outbox` | Correction events written with the correction and relayed to agents-service; delivered and replaced rows are pruned after 7 days | built |
| `documents_exports` | One row per file a person asked to have made from a version of a written item: who, the format, the state and the person's time zone; one is made at a time for a person, version and format | built |
| examples | Confirmed corrections as few-shot examples for the type | planned (planned) |

## Databases

Which databases Ops AI runs on, how tenants are kept apart on each, and the rules every table follows to run on
both are on the [data](data.md#databases) page.
