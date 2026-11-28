# HTTP API

Status: current.

A claims system written in Java, or a scheduler that can only send HTTP requests, still needs to start a workflow and
read what happened. The HTTP API is the one every console screen, SDK call and `opsai` command already uses, so
anything you can do in the product you can do from any language, under the same permissions.

## Call it from any language

<!-- site: steps -->
1. **Create a key.** A team admin creates an API key in the console under Settings › Team › API keys and gives it the scopes it needs.
2. **Send it.** Put the key in `X-Api-Key` and the team in `X-Team-Id` on each request.
3. **Read the reply.** Use the `data` in the reply, and follow `pagination.hasNext` when a list has more rows.

List the team's agents with a key:

```bash
curl "https://ops.example.com/api/agents/v1/agents?pageSize=2" \
  -H "X-Api-Key: $OPS_API_KEY" \
  -H "X-Team-Id: team_claims"
```

You get a page of agents, with the paging fields beside it:

```json
{"success": true, "data": {"data": [{"id": "agt_...", "name": "Dispute intake"}, {"id": "agt_...", "name": "Fee refunds"}],
  "pagination": {"page": 1, "pageSize": 2, "total": 5, "totalPages": 3, "hasNext": true, "hasPrev": false},
  "facets": {}}}
```

If the reply is a 401, the key is missing or unknown. If it is a 403 with `team_forbidden`, the key's team is not the
team in `X-Team-Id`.

## What you risk by guessing

A script that assumes one big page of results misses rows without an error, because a list answers at most 50 rows. A
script that sends an extra field is refused with a 400, and a script that retries a write without an idempotency key
can run it twice. The sections below say how to avoid each.

## How a call is shaped

| Part | Behaviour |
|---|---|
| Address | One address per install. Each area sits under its own prefix: `/api/platform`, `/api/agents`, `/api/tools`, `/api/kb`, `/api/files`, `/api/documents` |
| Sign-in | An API key in `X-Api-Key`, or a person's session token in `Authorization: Bearer`. A key belongs to one team, is shown once and stored only as a hash. Its scopes are `read` (look things up) and `write` (start runs and change records); a key without `write` can only send read methods |
| Narrow keys | A key can also be made for one target: one agent, one workflow or one MCP link. A key for an agent or a workflow needs the `write` scope, and a key for an MCP link reads only |
| Team | `X-Team-Id` names the team the call acts in; the caller must belong to it. A caller in exactly one team may leave it out |
| Replies | Every success answers `{"success": true, "data": ...}` |
| Lists | `data` holds a page: `data`, `pagination` (`page`, `pageSize`, `total`, `totalPages`, `hasNext`, `hasPrev`) and `facets` (counts per filter value). 20 rows by default, at most 50; follow `pagination.hasNext` for the rest |
| List query | `page`, `pageSize`, `search`, `sortBy`, `sortOrder` (`asc` or `desc`), `ids` (repeated, at most 1000) and the list's own filters, each repeated once per value |
| Errors | Every refusal answers `{"success": false, "error": {"code", "message", "status", "requestId", "kind", "retryable", "details"}}` with the HTTP status of `error.status`. Branch on `code`; `kind` is `input`, `refused`, `upstream`, `timeout` or `internal`; quote `requestId` to support |
| Bodies | Request bodies are closed: a field a route does not declare answers 400 `validation_failed` |
| Retries | Reads can be retried. A write is safe to send again only when its route takes an `Idempotency-Key` header and the call sends one |
| Starting a run | `POST /v1/runs` starts a live run unless the body says `"mode": "test"`. A `runKey` of up to 200 characters makes a second start with the same key for the same workflow the same run |

## Where each area's routes live

<!-- site: cards -->
| Area | What it covers |
|---|---|
| [Platform](https://opsai.chanl.ai/docs/services/platform-service/api/me/me_me) | You, teams, members, roles, API keys, policies, sign-in providers and the audit log |
| [Agents and workflows](https://opsai.chanl.ai/docs/services/agents-service/api/agents/agents_list_agents) | Agents, workflows, runs, Human tasks, cases, chats and skills |
| [Tools](https://opsai.chanl.ai/docs/services/tools-service/api/apps/apps_list_apps) | Apps, tools, connections, secrets, the egress list and the MCP addresses |
| [Knowledge](https://opsai.chanl.ai/docs/services/kb-service/api/knowledge-bases/knowledge_bases_list_knowledge_bases) | Knowledge bases, sources, items and search |
| [Files](https://opsai.chanl.ai/docs/services/files-service/api/files/files_list_files) | Uploads, downloads, storage settings, retention and legal holds |
| [Documents](https://opsai.chanl.ai/docs/services/documents-service/api/document-types/document_types_list_types) | Document types, readings and extractions |

Each page is generated from the area's published API description, so it matches the release you run.

## Limits

- Model aliases and keys are managed by an account admin in the console or with `opsai models`. The AI gateway's own
  routes are internal.

## Next

<!-- site: cards -->
- **[Python SDK](../sdk/python.md)**: The same routes as typed calls, with paging and retries handled.
- **[The opsai command line](cli.md)**: The same routes from a terminal.
- **[SDK 1.0.0 changelog](../sdk/changelog.md)**: What changed in the routes for 1.0.0.
