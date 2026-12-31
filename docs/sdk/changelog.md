# Changelog

Status: current.

Each release lists its highlights, the breaking changes and required actions, the upgrade steps, deprecations and fixes.
The Python SDK, the TypeScript SDK and `opsai` carry the product's version number. Every entry is also on
[What's new](../guide/whats-new.md). Required actions in full are on [Upgrading](upgrading.md).

## Releases

### Version 2.0.0

Not released yet. Upgrade from 1.0.0 or later.

**Highlights**

- Both SDKs use only the credential and address you pass, so a script acts as the key or person you chose and never as one the environment or a saved login happened to hold.
- `OpsAI.from_login()` in Python and `OpsAI.fromLogin()` in TypeScript read the sign-in `opsai login` saved, by profile name or the current one.
- `opsai kb set` sets every search setting of a base: `--mode`, `--meaning-weight`, `--keyword-floor`, `--meaning-floor` and `--passages`, beside rerank, the query model and rewrite.
- `opsai kb set` also sets how many chunks of one document come back (`--chunks-per-document`), when a chunk counts as an answer (`--answer-keyword-floor`, `--answer-meaning-floor`) and the lowest rerank score (`--rank-floor`).
- `opsai kb set-source` changes a source's settings from the command line, and `opsai kb add-source` takes the same options: collection, owner, sensitivity, tags, OCR, the cleaning switches, the split steps, and `--settings @file.json` for rules and metadata mapping.
- `opsai kb preview-split` shows what other cleaning and split settings would make of one document before you save them. In the SDKs it is `ops.raw.kb.sources_preview_split`.
- `opsai kb push --url` stores the address of the page an item came from, and an answer that cites the item links to it. `ops.knowledge.push` takes `url` in both SDKs.
- `opsai kb search` narrows one question: `--collection`, `--filter key=value` (repeat it, with `--match any` for either), `--keyword-floor`, `--meaning-floor` and `--limit`. With none of them it sends the question alone, as before.
- `opsai kb search` says which steps of a search did not run and why, one line each, and ends with the tokens each step cost. From code, `cost` on a search or a query names the rewrite, the rerank and the answer beside `embeddingTokens`.
- Both SDKs filter knowledge lists: bases by template and health, sources by type and status, and a source's syncs and documents by status.
- `jobs` in both SDKs and `opsai jobs` list background jobs, try a failed one again and stop one.
- Programs sharing one saved sign-in no longer sign each other out. `opsai logout` ends it on the server and removes its tokens.
- `opsai` takes `--profile`, `--team`, `--base-url`, `--json` and `--quiet` before or after the verb in every area; the one after the verb wins.

**Breaking changes and required actions**

- SDK callers: `OpsAI()` and `new OpsAI()` raise `MissingCredential`. Pass `api_key=` (`apiKey`) and `base_url=` (`baseUrl`), or use `from_login` (`fromLogin`).
- SDK callers: no SDK reads `OPS_BASE_URL`, `OPS_API_KEY`, `OPS_TOKEN`, `OPS_TEAM` or `OPS_PROFILE`. Read them in your script and pass them. The `opsai` command line still reads them.
- SDK callers: the `profile` argument is removed from `OpsAI(...)` and `new OpsAI({...})`. Use `OpsAI.from_login("name")` or `OpsAI.fromLogin('name')`.
- TypeScript callers: a client that holds a person's token and an API key sends the token and not the key, as the Python client does.
- SDK callers: a channel's counts are typed `traffic24h`, `errors24h` and `activity7d`, the names the API sends. So are `traffic24h` and `errors24h` on the places an agent or a workflow is live (`GET /v1/agents/{agent_id}/live`, `GET /v1/workflows/{workflow_id}/live`).
- TypeScript callers: `files.upload` asks for its upload under a new repeat-safe key, the one the Python SDK gives. An upload retried across the upgrade is sent under the new key and may store the same bytes a second time, so finish retries before you upgrade or delete the extra file.
- Command line: `opsai kb set --rewrite` takes `off` or `rewrite`. `none` is no longer accepted: the service never kept it, so pass `off`.
- Command line: `opsai kb set` with no setting named exits 1 and saves nothing. It used to send an empty change and exit 0.
- Command line: `opsai kb changes` lists the open changes when no `--view` is given. It used to list the resolved ones, so a script that reads decided changes passes `--view resolved`. `--view` takes `open`, `mine`, `resolved` or `all` and refuses any other value.
- Command line scripts: `opsai agents list`, `opsai workflows types` and `opsai people me` print short lines for people. Add `--json` where a script reads their output; the JSON is unchanged.
- API callers: a knowledge base search that gives `settings`, `overrides`, `runtime` or `runAsId` a value is refused with a 400, `unsupported_field`. The four never had an effect; leave them out.
- MCP links: a link made before 2.0.0 names no knowledge bases, so its searches find nothing. Make the link again and choose its knowledge bases.
- Approvals: only an Admin approves their own request, unless a role has **Approve own requests** ticked on the Roles page. The upgrade clears it from every other role, and the two-person switch is gone.
- API callers: `residual` may be null on an AI Risk project, because a project can be unrated.
- Console: Tasks and Reviews offer **Assign to me** only. The API still takes an `assignee`.

**Upgrade steps**: [Upgrade to 2.0.0](upgrading.md#upgrade-to-200).

**Deprecations**: none. The old forms are removed.

**Fixed**

- TypeScript: `files.upload` of the same bytes under another name, type or purpose is taken, as in Python. It was refused, because the key was made from the bytes alone. The team still keeps one copy, under its first name; a knowledge file and any other file are kept as two. `idempotencyKey` names your own key.
- `opsai kb add-source --plugin ... --value` sends each value in the type the source declares, so a website's `follow_links=true` and `max_pages=200` arrive as a yes/no and a number. Every value used to be sent as a list of text. A value that does not fit its type is refused before the source is made.
- `opsai kb add-file` with a folder never sends a file from outside it. A link in the folder that points outside was followed and its target uploaded; it is now left out and named on the error stream with `outside_folder`.
- `opsai kb add-file` given two folders with the same name keeps the files of both, each named with the parent folder that tells them apart. A file of the second folder used to replace the same-named file of the first.
- `opsai kb items` shows each item's file type, such as `application/pdf`, in its last column. It used to show a dash.
- `opsai kb changes` shows where each change came from, its document's title and a summary. The origin and title columns used to be dashes.

### Version 1.3.0

2026-12-01. Upgrade from 1.0.0 or later.

**Highlights**

- A new agent starts from a chat. You describe the job, accept or change each drafted part, try it once and create it. **Draft part** redrafts a single part, and the chat builder works on every install.
- An agent page opens on Instructions, with tabs for the rest. The **Loop** tab picks how the agent works through a request: automatically, in one step, plan then carry out, with a supervisor, by handing the conversation over, or with a checked answer. The **Helpers** tab names the agents it may call or hand the chat to.
- An agent can be kept as one file. You check it, preview the change and save a draft, and a file that breaks a rule is refused with every mistake named. `POST /v1/agents` creates an agent from a whole file in one call.
- The test chat shows each reply's mode, its plan with each step's status, the helper asked and where the chat was handed over. **Run trace** opens every step of the reply.
- A reply can be stopped while it runs.
- Eval cases are written in the agent's file. They check modes, approval pauses, typed answer fields, cost and time, and publishing runs them first and stops when they fail.
- An agent step in a workflow waits in Human Tasks when its write needs approval, runs the write once when it is approved, and stops with the reviewer's reason when it is refused.
- Agents answer on Strands Agents. A reply waiting for approval resumes on any server without asking the model again, and each conversation keeps to its budget.
- Chat works on the documented thread routes and the thread stream. A dropped reply picks up where it stopped.
- Approvals now come only from the tool gateway, which checks the change again before it approves.
- A Python function is published as a tool with `ops.tools.publish` or `opsai tools publish file.py:fn`.
- A knowledge base test shows the base's own written answer with citations, and each search result says where its passage sits.
- You can delete one document from a source, and Word files and slide decks open as pages beside their text.
- Builders add their own team's secrets, and the agent tools picker has Select all and Clear.
- SDK and command line: `opsai agents draft`, `validate`, `apply`, `export` and `loops`, `opsai chat stop` and `opsai tools publish`, with matching Python SDK verbs.

**Breaking changes and required actions**

- Installs: set `OPS_SESSION_TOKEN_KEY`. The agents service and its worker refuse to start without it.
- Installs: export your model-call and budget history before you upgrade if you need it. The upgrade deletes it, and from this release the model gateway keeps that history.
- API callers: a conversation's messages and settings list every field, with `null` for an empty one, so read `null` where a field used to be missing.

**Upgrade steps**: [Upgrade to 1.3.0](upgrading.md#upgrade-to-130).

**Deprecations**: none.

**Fixed**

- Knowledge search by meaning works on a new install, because start-up adds the embedding model alias.
- A knowledge file that cannot be read shows why.
- A picture-only PDF page, such as a diagram, is described and cited like any page, and Word notes with bold lines keep their sections.
- Chat answers questions that use a code tool.
- A tool call held for approval shows as waiting.
- A set spending cap holds against calls in flight.
- Importing an OpenAPI document by operation name works again in the SDKs and `opsai tools import`.
- In workspaces created before this release, every role that can chat can rename and hide its own conversations.
- Withdrawing an agent no longer fails when two changes set up the same event workflow at once.
- The embedded chat loads less code.

### Version 1.2.2

2026-11-29. Upgrade from 1.0.0 or later.

**Highlights**

- Every account can chat on the install's shared model until an admin picks its own.
- Account admins make and re-point their own model aliases.
- Each account sees and calls only its own model connections and aliases.
- Model key checks, model lists and the chat model use your saved connection's address, such as your gateway.
- Knowledge keeps the last good version of a file while a new version waits for its scan.
- A run that waits says what it waits for and how it continues.
- A new workflow step joins the step you selected.
- `opsai models shared` shows the install's shared default model.

**Breaking changes and required actions**

- Upgrading deletes every account's model connections and aliases. Admins make them again.
- Only Admin, or a role given the Team settings permission, changes a team's default agent.
- A version's `inputPerMillion` and `outputPerMillion` go together or not at all.
- Service tokens need the `tools:view` scope on the sign-in check, fence and abandon routes.

**Upgrade steps**: [Upgrade to 1.2.2](upgrading.md#upgrade-to-122).

**Deprecations**: none.

**Fixed**

- Signing in right after a workflow step asks for it continues the run.
- Canvas keys work again after you close a step.
- A broken or unreadable file says why on the run page, and scans are read as in chat.
- Evals list a case with no reply apart from failed cases.
- Sending a chat message or an approval no longer fails with a server error.
- A schedule that never ran reads Not run yet.
- A prompt containing `{{ }}` text cannot be saved, and a rule that reads a missing field fails the run.
- A fresh local install no longer stops at the demo model step.

### Version 1.2.1

2026-11-28. Upgrade from 1.0.0 or later.

**Highlights**

- Human Tasks name each step in plain words, show the amount, and say how many approvals a task needs and whether you gave yours.
- Publishing a workflow with a tool step on an install without a tool gateway says the gateway is missing.

**Breaking changes and required actions**

- A review step in a workflow you started waits in Human Tasks for your Approve click.

**Upgrade steps**: [Upgrade to 1.2.1](upgrading.md#upgrade-to-121).

**Deprecations**: none.

**Fixed**

- Knowledge search uses keywords while every piece is embedded again after an admin changes the embedding model.
- On a narrow screen the task bar wraps, so Approve, Reject and More stay in reach.

### Version 1.2.0

2026-11-26. Upgrade from 1.0.0 or later.

**Highlights**

- Workflows run on a schedule: every few minutes, hours or days, on chosen weekdays, between set hours, in your time zone.
- Schedule changes appear in the audit log, and an agent can be put on a schedule from its Channels tab.
- An agent's tools are grouped by app, and a picker adds all of an app's tools at once.
- Admins connect OpenAI, Anthropic, Google Gemini, Amazon Bedrock or any OpenAI-compatible address, and each agent's model settings offer only what its model supports.
- The model aliases list shows how many agents use each alias.
- An agent's brief holds Tone, Context and up to five sections of your own.
- A skill with parts has a Split skills button.
- Files has a Watched folders tab. A file over 25 MB is listed once under Failed files.
- SDK and command line: `opsai workflows schedule`, `files watch`, `agents sections`, `agents sections-reset`, and `models provider-types`, `catalog` and `knobs`.

**Breaking changes and required actions**

- A schedule saved with a field its kind does not have is refused.
- A model connection whose address is not a web address is refused.
- Only the workspace owner changes model aliases. Release 1.2.2 returns this to account admins.

**Upgrade steps**: [Upgrade to 1.2.0](upgrading.md#upgrade-to-120).

**Deprecations**: none.

**Fixed**

- A schedule saved shortly before its time runs that time.
- A schedule shows only its own skipped-run reason.
- Knowledge sources with older time formats keep syncing.
- Long lists in tables show the first few values and a +N more link.
- Run pages and browser tabs show the workflow's name.
- An agent version waiting for review can be withdrawn, edited and sent again.
- Where an agent is live lists only workflows of teams you may view.

### Version 1.1.1

2026-11-25. Upgrade from 1.0.0 or later.

**Highlights**

- Creating an API key offers Read and Write, the two scopes a key is checked against.

**Breaking changes and required actions**

- None.

**Upgrade steps**: [Upgrade to 1.1.1](upgrading.md#upgrade-to-111).

**Deprecations**: none.

**Fixed**

- A value named as an SSN, an account, a card or a tax ID is masked in chat, on run and batch pages, in results downloads and in logs, numbers included.

### Version 1.1.0

2026-11-25. Upgrade from 1.0.0 or later.

**Highlights**

- The Ops Assistant drafts an agent and invites people for you, with only the rights your role gives you.
- A role's page has Give role, for a person or a group.
- A failed run has Redrive, which sends it again from the step that failed. Many runs can be redriven or cancelled at once.
- Admins see every person's app sign-ins and can end one.
- You can try one skill path or workflow step on the account you pick. Every write is shown as a plan first.
- A skill is written as plain text, with `@`, `if` and `else` paths and `stop`, and saves itself as you type.
- An agent's brief has Hand off when and Examples headings, a Draft button and View prompt.
- An agent's Channels tab lists every way to reach the agent, and its Evals tab holds saved cases with checks a model judges.
- A failing blocking eval stops an agent from publishing.
- The person who sent a version for review can withdraw it.
- A run is held to its trigger's inputs whichever way it starts. A value of the wrong type or a missing required field is refused, naming the field.
- Workflows keep your changes until you publish, and tell you who saved first.
- Roles can be given to groups, and a team's admin sets the team's approval rules.
- Long lists search, sort and page on the server.
- SDK and command line: agent eval cases and runs in both SDKs, `opsai agents references`, `add-reference` and `publish-check`, `opsai runs redrive` and `bulk`, `opsai apps people` and `end-sign-in`, and `opsai memories list --search`.

**Breaking changes and required actions**

- People decide their own requests where their role lets them. Turn on the two-person rule to require someone else.
- An app set to Each person signs in cannot be called by a run no person started. `person_or_team` and `teamBackup: true` are refused.
- `GET /v1/teams`, `/v1/templates` and `/v1/me/memories` return pages.
- `GET /v1/team-names` needs `ids`, and `GET /v1/people-names` needs `emails`.
- Reading runs, run events and workflows needs `workflows.view`.
- A save of an agent, skill or workflow names the copy it was made on and is refused with 409 `stale_base` if another save came first.
- The route that made a version from the editor's copy is removed.
- `POST /v1/tool-modules/discover` no longer returns the operations.

**Upgrade steps**: [Upgrade to 1.1.0](upgrading.md#upgrade-to-110).

**Deprecations**: none.

**Fixed**

- Events that keep failing stop retrying after about ten minutes.
- A busy team no longer stalls other teams' runs.
- A restarted workflow does not pay twice for an AI step.
- A reply no longer stops when an agent calls tools together.
- A long or blank name no longer breaks saving.
- A budget holds when agents are asked at once.

### Version 1.0.0

2026-11-19.

**Highlights**

- An agent is written as a brief: purpose, goal, how to answer and never rules in one document, with `@` to add a tool, knowledge base or skill.
- A skill holds numbered steps with checks, and its write actions run only at their step.
- Agents that ask other agents spend from one shared budget.
- Chats show which step a skill is on and how it ended.
- Every list returns a page of at most 50 rows, every refusal has one error format, and unknown request fields are refused.

**Breaking changes and required actions**

- List callers follow `pagination.hasNext`, send only declared fields and branch on the error class or `code`. See [SDK and API changes in 1.0.0](#sdk-and-api-changes-in-100).

**Upgrade steps**: [Upgrade to 1.0.0](upgrading.md#upgrade-to-100).

**Deprecations**: none.

**Fixed**

- Reload on a skill keeps what you typed.
- Scheduled agent runs no longer ask other agents.
- A refused event names the workflow that did not run and the field that was wrong.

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
- **[Upgrading](upgrading.md)**: Required actions and upgrade steps for each release.
- **[What's new](../guide/whats-new.md)**: Every change people notice, newest first.
- **[HTTP API](../reference/http-api.md)**: The list query, the page and the error body.
