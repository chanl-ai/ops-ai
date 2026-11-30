# Changelog

Status: current.

If you run Ops AI or write code against its API, SDKs or command line, this page says what each release lets people
do and where to look when something behaves differently after an upgrade. The Python SDK, the TypeScript SDK and the
`opsai` command line carry the same version number as the product. Every line of every release is on
[What's new](../guide/whats-new.md), and what to do before each upgrade is on [Upgrading](upgrading.md).

## Releases

<!-- site: steps -->
1. **Read the release you are moving to.** Each release below lists what people can now do.
2. **Read its upgrade notes.** [Upgrading](upgrading.md) has one section for each release, with the changes that need action.
3. **Check your own code.** The SDK and command line additions are listed under each release.

### Version 1.2.2

Released 29 November 2026. Upgrade notes: [Upgrade to 1.2.2](upgrading.md#upgrade-to-122).

- Upgrading deletes every account's model connections and aliases, so admins make them again; see the upgrade notes.
- Every account can chat on the install's shared model until an admin picks its own. The install's address and key stay hidden.
- Account admins make and re-point their own model aliases. Each account sees and calls only its own model connections and aliases.
- When you check a key, list models or choose the chat model, Ops AI now uses your saved connection's address, such as your gateway, instead of the provider's default.
- Knowledge keeps the last good version of a file while a new version waits for its scan.
- If you sign in right after a workflow step asks you to, the run now continues instead of waiting for your next sign-in. A run that is waiting now says what it waits for and how it continues.
- A new workflow step joins the step you selected, and the canvas keys work again after you close a step.
- When a file is broken or unreadable, the run page says why in plain words. Scanned files are read the same way as in chat.
- Evals list a case that got no reply separately from cases that failed.
- Only a team's admins, or a role given the Team settings permission, change the team's default agent.
- Sending a chat message or an approval no longer fails with a server error.
- Schedules read Not run yet until they have run once.
- SDK and command line: `opsai models shared` shows the install's shared default model as your account sees it.

### Version 1.2.1

Released 28 November 2026. Upgrade notes: [Upgrade to 1.2.1](upgrading.md#upgrade-to-121).

- Human Tasks name each step in plain words, show the amount, and say how many approvals a task needs and whether you gave yours.
- A review step in a workflow you started waits in Human Tasks for your Approve click, so no write runs unseen.
- Publishing a workflow with a tool step on an install without a tool gateway says the gateway is missing.
- Knowledge search uses keywords while every piece is embedded again after an admin changes the embedding model.
- On a narrow screen the task bar wraps, so Approve, Reject and More stay in reach.

### Version 1.2.0

Released 26 November 2026. Upgrade notes: [Upgrade to 1.2.0](upgrading.md#upgrade-to-120).

- Workflows can run on a schedule: every few minutes, hours or days, on chosen weekdays, between set hours and in your time zone. Each change shows in the audit log.
- Agents can be put on a schedule from their Channels tab.
- An agent's tools are grouped by app, and a picker adds all of an app's tools at once.
- Admins can connect OpenAI, Anthropic, Google Gemini, Amazon Bedrock or any OpenAI-compatible address, and each agent's model settings offer only what its model supports.
- The model aliases list says how many agents run on each alias.
- An agent's brief can hold Tone, Context and up to five sections of your own.
- A skill with parts has a Split skills button that makes one skill of each part.
- Files has a Watched folders tab where admins and builders watch a connected app's folders. A file over 25 MB is listed once under Failed files.
- SDK and command line: `opsai workflows schedule`, `opsai files watch`, `opsai agents sections`, `opsai agents sections-reset` and `opsai models provider-types`, `catalog` and `knobs`.

### Version 1.1.1

Released 25 November 2026. Upgrade notes: [Upgrade to 1.1.1](upgrading.md#upgrade-to-111).

- Creating an API key offers Read and Write, the two scopes a key is checked against.
- A value named as an SSN, an account, a card or a tax ID is masked in chat, on run and batch pages, in results downloads and in logs, numbers included.

### Version 1.1.0

Released 25 November 2026. Upgrade notes: [Upgrade to 1.1.0](upgrading.md#upgrade-to-110).

- The Ops Assistant can draft an agent and invite people for you, with only the rights your role gives you.
- A role's page has Give role, which gives the role to a person or a group.
- A failed run has Redrive, which sends it again from the step that failed, and many runs can be redriven or cancelled at once.
- Admins see every person's app sign-ins and can end one.
- You can try one skill path or workflow step on the account you pick. Reads run, and every write is shown as a plan first.
- A skill is written as plain text, with `@` to mention things, `if` and `else` paths, and `stop`. Skills save themselves as you type.
- An agent's brief has Hand off when and Examples headings, a Draft button that proposes text from a description, and View prompt.
- An agent's Channels tab lists every way to reach the agent, and its Evals tab holds real saved cases with checks a model judges.
- A failing blocking eval stops an agent from publishing.
- The person who sent a version for review can withdraw it.
- A run is held to its trigger's inputs whichever way it starts: a value of the wrong type or a missing required field is refused, naming the field.
- Workflows keep your changes until you publish, and tell you who saved first instead of replacing their work.
- Roles can be given to groups, and a team's admin sets the team's approval rules.
- Long lists search, sort and page on the server: teams, templates, memories, cases, roles, keys and tool calls.
- SDK and command line: agent eval cases and runs in both SDKs, `opsai agents references`, `add-reference` and `publish-check`, `opsai runs redrive` and `bulk`, `opsai apps people` and `end-sign-in`, and `opsai memories list --search`.

### Version 1.0.0

Released 19 November 2026. Upgrade notes: [Upgrade to 1.0.0](upgrading.md#upgrade-to-100).

- An agent is written as a brief: purpose, goal, how to answer and never rules in one document, with `@` to add a tool, knowledge base or skill.
- A skill holds numbered steps with checks, and its write actions run only at their step.
- An agent that asks other agents spends from one shared budget, and an agent's changes in one reply run one at a time.
- Chats show which step a skill is on and how it ended.
- Every list answers a page of at most 50 rows, every refusal has one error format, and unknown request fields are refused (details below).

## SDK and API changes in 1.0.0

If a loop sees only some of your agents, a request that worked before answers 400, or an error handler no longer
matches, the cause is probably one of the changes from 0.1.0 to 1.0.0 of the Python SDK, the TypeScript SDK and the
opsai command line. The tables below list each one.

Version 1.0.0 follows the API's move to one list contract, closed request bodies and one error format. Old parameter
names and reply shapes are gone, with no aliases. If your code uses the SDK nouns, such as `ops.agents.list()`, or
`opsai`, most of it keeps working. Code that calls routes directly, through `raw` or over HTTP, needs the changes below.
[Upgrading](upgrading.md#upgrade-to-100) shows each pattern with before and after.

### What to check first

<!-- site: steps -->
1. **Find every list you read.** A list answers at most 50 rows, so a loop that read one big page now misses rows until it
   follows `pagination.hasNext`.
2. **Find every request body you build by hand.** A field the route does not declare answers 400 `validation_failed`.
3. **Find every error handler.** Branch on the SDK's error class or on `code`, because the status codes changed.

If you skip these checks, code that ran without errors can quietly return fewer rows than before, and only a count
against the console shows it.

### What changes for every caller

| Change | What to do |
|---|---|
| Every list answers a page: `data`, `pagination` and `facets` (counts per filter value). 20 rows by default, at most 50; a larger `pageSize` is answered at 50 | Follow `pagination.hasNext`, or use the SDK nouns, which follow every page at 50 rows |
| A list asked for 100 or 200 rows now answers 50 without an error | Same as above. A loop that read one big page misses rows until it pages |
| `ids` takes at most 1000 values per call | Ask in batches |
| A request body with a field the route does not declare answers 400 `validation_failed` | Send only the declared fields; the SDK nouns do |
| Every refusal answers one body, `{success: false, error: {code, message, status, requestId, kind, retryable, details}}`, with a status that matches the code | Branch on the SDK's error class or on `code`. A 500 that stood for a missing team or an unscanned file is now a 400 or 409 with its own code |
| `GET /v1/me` carries the caller's `permissions` | Read them instead of asking per action |

### SDK nouns and CLI commands

| Python | TypeScript | Command line | Change |
|---|---|---|---|
| `ops.apps.list(connected, search, ids)` | `ops.apps.list({connected, search, ids})` | `opsai apps list [--connected] [--search]` | follows every page of `GET /v1/apps`; `search` and `ids` are new |
| `ops.secrets.list(search, ids)` | `ops.secrets.list({search, ids})` | `opsai secrets list [--search]` | follows every page of `GET /v1/secrets`; rows now include an account's secret parts, marked `readOnly` |
| `ops.models.providers(search)`, `ops.models.keys(search)` | none | `opsai models providers`, `opsai models keys` | follow every page; `search` is new |
| `ops.raw.platform.members_list_members` | same | `opsai people list`, `opsai people roles` | Follow every page of members and roles. Before, only the first 20 were read |
| `ops.raw.files.files_list_files` | same | `opsai files list`, `opsai test-data clean` | every page, 50 rows a page (was 100, which now answers at 50) |
| `ops.raw.documents.document_types_list_types`, `documents_file_extractions` | same | `opsai documents types`, `opsai documents extractions` | every page; the types reply is `{data, pagination, facets, canCreate}` |
| `ops.raw.kb.*_list_*` | same | `opsai kb bases`, `documents`, `sources`, `items`, `changes`, and `--kb` names in chat scripts | every page, 50 rows a page |
| `ops.raw.tools.tool_modules_list_modules` | same | `opsai tools list` | every page |

### Route changes

#### Files

| Route | Change |
|---|---|
| `GET /v1/files` | `pageSize` default 20 and largest 50 (was 25 and 100); new `sortBy` (`name`, `uploadedAt`), `sortOrder`, `ids`; a `page` past the end answers the last page; `facets` no longer counts a `None` key |
| `PUT /v1/files/{file_id}/data` | the body is a declared body type |
| `PUT /v1/settings/storage`, `POST /v1/settings/storage/test` | the bodies are declared body types |
| `POST /v1/files/{file_id}/download-url` | body optional, `{}` when absent |
| `GET /v1/files` (row), `GET`/`PUT /v1/settings/storage` (`retentionClasses`) | rows are typed: scan, retention, legal hold, storage location and retention class |

#### Documents

| Route | Change |
|---|---|
| `GET /v1/document-types` | The reply is a page: `data` replaces `items`. The route takes `search`, `ids`, `sortBy` and `sortOrder` |
| `GET /v1/documents/extractions` | shared `ListQuery`: page size at most 50 |
| Readings and extraction replies | the generated types are narrower, and names such as `Page` and `Block` start with `Reading` |

#### Platform

| Route | Change |
|---|---|
| `GET /v1/me` | reply carries `permissions` |
| `GET /v1/settings/members` | paged (20, at most 50) with `search`, `sortBy`, `ids`; `facets` |
| `GET /v1/api-keys` | `data` is a page; follow `pagination.hasNext` |
| `GET /v1/settings/teams` | paged; `status=active` lists active teams first |
| `GET /v1/audit` | at most 50 a page; stop on `pagination.hasNext`, not on an empty page |
| `GET /v1/roles`, `GET /v1/roles/{roleId}/holders`, `GET /v1/people/{personId}/role-grants` | a page, not an array |
| `GET /v1/roles/{roleId}/holders` | `ids` matches the holder `id` the reply shows |
| `POST /v1/settings/members/invite`, `POST /v1/settings/members/role` | `role` accepts `chat_user` |

#### Knowledge

| Route | Change |
|---|---|
| `GET /v1/knowledge-bases`, `GET /v1/sources`, `GET /v1/sources/{id}/runs`, `GET /v1/sources/{id}/items` | `pageSize` default 20, largest 50; `sortBy`, `sortOrder`, `ids`; `search` on runs |
| `GET /v1/knowledge-bases/{kb_id}/documents` | `pageSize` at most 50 |
| `GET /v1/knowledge-bases` | `templateId` is a filter given once per value |
| `POST /v1/sources` | no team resolved answers a refusal; send `X-Team-Id` |
| `POST /v1/sources/{id}/items`, `POST /v1/knowledge-bases/{kb_id}/pages` | 409 `file_not_ready` for a file not yet scanned clean; refusals for items a source's rules leave out |
| Every kb body | unknown body fields answer 400; send only declared fields |

#### Tools

| Route | Change |
|---|---|
| `GET /v1/egress/hosts` | shared page; `search`, `ids`; at most 50 a page (was 200) |
| `GET /v1/tool-modules/{module_id}/operations/{op_id}/mocks` | a page: follow `pagination.hasNext` past 20 mocks |
| `GET /v1/mcp-links` | a page: `data.data` and `pagination` |
| `GET /v1/secrets` | A page, with `search` and `ids`. The bare array is gone |
| `GET /v1/tool-modules/grants` | at most 50 a page (was 100); `view` as before |
| `GET /v1/tool-modules` | at most 50 a page (was 200); `sortOrder=asc` for an ascending sort; `templateId` is a list of values |
| `GET /v1/apps` | A page, not an array, with `search` and `ids` |

#### Agents and workflows

| Route | Change |
|---|---|
| `GET /v1/agents` | `pageSize` default 20, largest 50 (was 25 and 200); `ids`; `sortBy` alone sorts descending (send `sortOrder=asc`); `templateId` is no longer an argument of the generated call; search is case-insensitive on name, role and slug |
| `GET /v1/skills` | `pageSize` defaults to 20 and the largest is 50 (was 25 and 200). The route takes `search` and `ids`, and a page past the end answers the last page |
| `GET /v1/guardrails` | always a page (`data`, `pagination`, `facets`), never a bare array; `pageSize` 20 and 50; `search`, `ids` |
| `GET /v1/widgets` | always a page, never a bare array; `pageSize` 20 and 50; `search`, `ids` |
| `GET /v1/workflows/{workflow_id}/forms` | a page, not an array; `search`, `ids` |
| `GET /v1/cases` | `pageSize` default 20, largest 50 (was 25 and 100); `ids`; `sortBy` and `sortOrder` change nothing |
| `GET /v1/case-types`, `GET /v1/task-types` | a page, not an array; `search`, `ids` |
| `GET /v1/runs` | `pageSize` default 20, largest 50 (was 25 and 100); `ids`; newest first, then id descending; the `workflow_id` spelling is gone, send `workflowId` (the generated argument stays `workflow_id`) |
| `GET /v1/threads` | a page, not an array; `ids`; `sortBy=updatedAt` with `sortOrder`; only threads the caller may read are counted |
| `GET /v1/threads/{thread_id}/inbox` | a teammate who cannot read the thread gets 404 `not_found` (was 200) |
| `GET /v1/workflows/definitions` | `pageSize` default 20, largest 50 (was 25 and 200); `ids`; `status` |
| `GET /v1/workflows`, `GET /v1/workflows/{workflow_id}/runs` | `status` is a declared, repeated parameter |
| `POST /v1/workflows/{workflow_id}/batches` | an unknown body field answers 400 `validation_failed`; the body is `fileId`, `mode`, `dryRun` |
| `POST`, `PATCH` form routes (`/v1/workflows/{workflow_id}/forms`, `/v1/forms/{form_id}`, `/v1/forms/public/{slug}/submit`, `/v1/forms/{slug}/members`) | an unknown body field answers 400 `validation_failed`; a link token for another tenant answers 404 |

SDK nouns and commands added or changed for these routes:

| Python | TypeScript | Command line | Change |
|---|---|---|---|
| `ops.agents.list`, `ops.cases.list`, `ops.runs.list`, `ops.tasks.list`, `ops.threads.list`, `ops.workflows.list` | same, as async iterators | `opsai agents list [--search]`, `opsai cases list`, `opsai runs list`, `opsai tasks list`, `opsai workflows list [--status]` | every page, 50 rows a page; no first-page-only reads and no page size above 50 |
| `ops.skills`, `ops.guardrails`, `ops.widgets`, `ops.case_types`, `ops.task_types` | `ops.skills`, `guardrails`, `widgets`, `caseTypes`, `taskTypes` (`list`, `get`) | `opsai skills\|guardrails\|widgets list [--search] [--id]`, `opsai cases types`, `opsai tasks types` | new nouns |
| `ops.workflows.forms(workflow_id)` | `ops.workflows.forms(workflowId)` | `opsai workflows forms <id>` | new |
| `ops.workflows.start_batch(workflow_id, file_id, mode, dry_run)` | `ops.workflows.startBatch(workflowId, fileId, {mode, dryRun})` | `opsai workflows batch-start <id> --file-id` | new; sends only the declared fields |
| `ops.threads.inbox(thread_id)` | `ops.threads.inbox(threadId)` | `opsai threads inbox <id>` | new; 404 for a thread the caller cannot read |
| `ops.threads.list` | same | `opsai threads list [--graph] [--id]`, `show` | new CLI area |

## Next

<!-- site: cards -->
- **[Upgrading](upgrading.md)**: What to do before and after each release.
- **[What's new](../guide/whats-new.md)**: Every change people notice, newest first.
- **[HTTP API](../reference/http-api.md)**: The list query, the page and the error body.
