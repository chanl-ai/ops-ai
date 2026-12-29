# HTTP API

Status: current.

A claims system written in Java, or a scheduler that can only send HTTP requests, still needs to start a workflow and
read what happened. The HTTP API is the one every console screen, SDK call and `opsai` command already uses, so
anything you can do in the product you can do from any language, under the same permissions.

## Call it from any language

<!-- site: steps -->
1. **Create a key.** A team admin creates an API key in the console under Settings › Team › API keys and gives it the scopes it needs.
2. **Send it.** Put the key in `X-Api-Key` and the team in `X-Team-Id` on each request.
3. **Read the reply.** A list's rows are in `data.data`, because the reply's own `data` holds the page. Follow `pagination.hasNext` when a list has more rows.

List the team's agents with a key. `ops.example.com` is a placeholder for your install's address, and `team_claims` for
your team's id. You get a page of agents, with the paging fields beside it.

<!-- site: exchange caption="Listing two agents with a key: the rows sit one level down, beside the paging fields" -->
```bash title="List the team's agents"
export OPS_API_KEY=ok_...
export OPS_TEAM=team_claims
curl "https://ops.example.com/api/agents/v1/agents?pageSize=2" \
  -H "X-Api-Key: $OPS_API_KEY" \
  -H "X-Team-Id: $OPS_TEAM"
```

```json status="200 OK"
{"success": true, "data": {"data": [{"id": "agt_...", "name": "Dispute intake"}, {"id": "agt_...", "name": "Fee refunds"}],
  "pagination": {"page": 1, "pageSize": 2, "total": 5, "totalPages": 3, "hasNext": true, "hasPrev": false},
  "facets": {}}}
```

If the reply is a 401, the key is missing or unknown. If it is a 403 with `team_forbidden`, the key's team is not the
team in `X-Team-Id`.

## Read every page and send only declared fields

A script that assumes one big page of results misses rows without an error, because a list answers at most 50 rows. A
script that sends an extra field is refused with a 400. A later release may add a value to a list of values a reply
holds (a status, a kind), so a client should accept values it does not know yet. A script that retries a write without an idempotency key can run
it twice. The table below says how to avoid each.

## How a call is shaped

| Part | Behaviour |
|---|---|
| Address | One address per install. Each area sits under its own prefix: `/api/platform`, `/api/agents`, `/api/tools`, `/api/kb`, `/api/files`, `/api/documents`. A route written `/v1/x` in an area's reference is served under that prefix, so `/v1/agents` is `/api/agents/v1/agents`. Model settings routes sit under `/api/models` |
| Sign-in | An API key in `X-Api-Key`, or a person's session token in `Authorization: Bearer`. The platform also accepts a key as `Authorization: Bearer ok_...`, which is how MCP clients send it. A key belongs to one team. It is shown once and stored only as a hash. |
| Key scopes | `read` lets a key look things up, and `write` lets it start runs and change records. A key without `write` can only send read methods |
| Narrow keys | A key can also be made for one target: one agent, one workflow or one MCP link. A key for an agent or a workflow needs the `write` scope, and a key for an MCP link reads only |
| Team | `X-Team-Id` names the team the call acts in; the caller must belong to it. A caller in exactly one team may leave it out |
| Replies | Every success answers `{"success": true, "data": ...}` |
| Lists | `data` holds a page: `data`, `pagination` (`page`, `pageSize`, `total`, `totalPages`, `hasNext`, `hasPrev`) and `facets` (counts per filter value). 20 rows by default, at most 50; follow `pagination.hasNext` for the rest |
| List query | `page`, `pageSize`, `search`, `sortBy`, `sortOrder` (`asc` or `desc`), `ids` (repeated, at most 1000) and the list's own filters, each repeated once per value |
| Errors | Every refusal answers `{"success": false, "error": {"code", "message", "status", "requestId", "kind", "retryable", "details"}}` with the HTTP status of `error.status`. Branch on `code`; `kind` is `input`, `refused`, `upstream`, `timeout` or `internal`; quote `requestId` to support |
| Bodies | Request bodies are closed: a field a route does not declare answers 400 `validation_failed` |
| Retries | Reads can be retried. A write is safe to send again only when its route takes an `Idempotency-Key` header and the call sends one |
| Held for Security | A route that names a host (`POST /api/tools/v1/apps`, `/v1/tool-modules/discover`, `/v1/tool-modules/{id}/operations/import`) answers 202 with `{"heldFor": "security", "host", "runKey"}` when the host is not on the egress list and the workspace asks Security. Nothing is saved. `runKey` is the human task's id; send the same request again once the task is approved. A refused task answers 422 `egress_host_refused` |
| Starting a run | `POST /v1/runs` starts a live run unless the body says `"mode": "test"`. A `runKey` of up to 200 characters makes a second start with the same key for the same workflow the same run |

## Where each area's routes live

<!-- site: cards -->
| Area | What it covers |
|---|---|
| [Platform](https://opsai.chanl.ai/docs/services/platform-service/api/me/me_get) | You, teams, members, roles, API keys, policies, sign-in providers and the audit log |
| [Agents and workflows](https://opsai.chanl.ai/docs/services/agents-service/api/agents/agents_list) | Agents, workflows, runs, Human tasks, cases, chats and skills |
| [Tools](https://opsai.chanl.ai/docs/services/tools-service/api/apps/apps_list) | Apps, tools, connections, secrets, the egress list and the MCP addresses |
| [Knowledge](https://opsai.chanl.ai/docs/services/kb-service/api/knowledge-bases/knowledge_bases_list) | Knowledge bases, sources, items and search |
| [Files](https://opsai.chanl.ai/docs/services/files-service/api/files/files_list) | Uploads, downloads, storage settings, retention and legal holds |
| [Documents](https://opsai.chanl.ai/docs/services/documents-service/api/document-types/document_types_list) | Document types, readings, extractions and splits of one file into its documents |

Each page is generated from the area's published API description, so it matches the release you run.

## Limits

- Model aliases and keys are managed by an account admin in the console or with `opsai models`. The AI gateway's own
  routes are internal.

## Next

<!-- site: cards -->
- **[Python SDK](../sdk/python.md)**: The same routes as typed calls, with paging and retries handled.
- **[The opsai command line](cli.md)**: The same routes from a terminal.
- **[Changelog](../sdk/changelog.md#sdk-and-api-changes-in-100)**: What changed in the routes for 1.0.0.
