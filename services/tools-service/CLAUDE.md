# tools-service: working rules

Status: current.

The tools service (`ops_tools`, :8720) is the only way a tool call leaves the platform. It owns the tool-module
registry behind the console's Tools pages, apps and their accounts (how the platform signs in to a system), secrets,
the egress allow-list, mailboxes, plugins, mocks, code-tool runs (sent to runner-service) and the call log. Every
call is decided by OPA (`policy/gateway.rego`): a write runs only with an approval token bound to the sha256 of its
canonical input and the run's lease generation. It also serves the MCP endpoint (`mcp_server.py`).

Its one model use, the check before sending (`send_check.py`), goes through models-service with its own model key;
it never holds a provider credential. It does not decide what an agent may hold: agents-service grants, and this
service checks the grant on each call. Shared service rules: [services/CLAUDE.md](../CLAUDE.md). Cross-folder
rules: [root guide](../../CLAUDE.md#folder-guides).

## Code

| Path | Holds |
|---|---|
| `src/ops_tools/__main__.py` | Start: settings, stores, OPA policy and review key written to OPA, plugin loading, `create_gateway_app` |
| `src/ops_tools/app.py` | The gateway app: `POST /v1/calls` (`:418`) and the routers mounted on it |
| `src/ops_tools/opa.py` | The OPA client and the decision input |
| `src/ops_tools/modules/` | Tool modules: registry routes, versions, security reviews, workflow approvals, OpenAPI import, the call log (`/v1/executions`, `routes.py:59`) |
| `src/ops_tools/connections/`, `auth/` | App accounts, sign-in kinds, OAuth with PKCE, keep-alive |
| `src/ops_tools/secrets/`, `store/secrets.py` | Secrets: written once, never returned, scrubbed from upstream answers |
| `src/ops_tools/plugins/` | Loads every plugin in `OPS_PLUGINS_DIR` (the repo's `plugins/` locally) and runs its tools; apps, templates and knowledge sources from plugins |
| `src/ops_tools/egress.py`, `egress_routes.py`, `held_hosts.py` | The allow-list; https on 443 to a listed host, address checked at connect |
| `src/ops_tools/executor.py`, `code_runs.py`, `mcp.py` | HTTP operations, code tools on runner-service, MCP upstreams |
| `src/ops_tools/store/` | All database code; every class extends `ops_store.Store`, and `store/tenancy.py` names the tenant role `ops_tools_tenant` and the system role `ops_tools_system` (cross-tenant listings, the relay, the audit sweep) |
| `policy/` | `gateway.rego` and `data.json`, loaded into OPA at start |
| `seed/tool_modules.json` | The dev registry, loaded in dev |
| `scripts/fake_bank/` | The fake bank (`api.bank.test`) that `make up` runs as `fakebank` |
| `scripts/fake_apps/` | The fake SharePoint and Confluence for knowledge sources, with a sample space and a control route: `make up` runs them as `fakeapps` (`OPS_FAKEAPPS=off` does not), `make fake-apps` connects them and changes them, and `docs/usecases/lib/fake_sharepoint_confluence.py` starts them inside a use case |
| `migrations/` | Its own chain, version table `alembic_version_tools` |
| `tests/` | Registry, routes, egress, import, MCP, secrets, plugins, against an in-process fake bank and MCP server; `fixtures/` |

## Run, test, lint

From this folder (`make help` lists every target):

| Task | Command |
|---|---|
| Serve in the foreground on :8720 | `make stop`, then `make run` |
| One test file | `make test T=tests/test_cors.py`, or from the root `make test PKG=services/tools-service T=tests/test_cors.py` |
| All of its tests | `make test` (starts compose first) |
| The gateway tests, which live in agents-service | `make test-gateway` |
| Lint, types, OpenAPI | `make lint`, `make typecheck`, `make openapi-check` (`make openapi` to regenerate) |
| Everything but the tests | `make checks` |
| Apply the chain | `make migrate` |
| Background process | `make logs FOLLOW=0`, `make health` |

Tests that need OPA start a private OPA container on a free port (`ops_service_kit.opa_server`, used in
`tests/conftest.py`); only the live stack uses :8181, because every tools-service start rewrites the review key and
policy in the OPA it is given.

## Try it as a person

```bash
make apps-list AS=builder                                          # the Apps page's cards
make tools-calls AS=builder LIMIT=5                                # the call log
make tools-run APP=plugin:acme.ticketdesk TOOL=ticketdesk_get_ticket INPUT='{"number": 1}' AS=builder
make api GET /v1/egress/hosts AS=security SVC=tools
make chat-calls THREAD=th_… AS=james                              # one chat thread's tool calls
```

Reference: [make/CLAUDE.md](../../make/CLAUDE.md).

## Rules for this service

| Rule | Detail |
|---|---|
| One egress | Every outbound request, discovery included, is https on 443 to an allow-listed host, resolved once and connected to the checked address; no proxies, no redirects |
| Writes need a token | OPA refuses a write without an approval token for exactly this input; a test for a new write path pairs the refusal with the success |
| Secrets | Written once from a person's request, never read back through any route, scrubbed from upstream answers, every use audited |
| Accounts | An account's credentials go only to the scheme, host and port of its `baseUrl` (`CONNECTION_HOST_MISMATCH` otherwise) |
| Plugins | A plugin that fails to load is logged with the reason and the others still load (`src/ops_tools/plugins/host.py`, `tests/test_plugin_load_failure.py`). There is no `GET /v1/plugins` route, although [docs/guide/plugins.md](../../docs/guide/plugins.md) names one |

## Known departures

- `ops_tools` imports `ops_agents.activities` (`registry.py:15`, `tools.py:12`, `__main__.py:17`) for the seed
  catalogue and local executors, so this service does not yet stand alone.
- The gateway's tests are in `../agents-service/tests/gateway` until that import is gone.

## Known traps

- A plugin tool refused before anything is sent => the refusal names its side (read or write); an unnamed side is read as may-have-run and never resent
- A new caller of the gateway => register its service in the gateway policy, or every call ends "caller identity is not registered"
- A team key's tool call => audit it as the team, not as a person
- A new discovery reply field => update the import presets test as well as the reply pin
- A People read => name its team and a typed result, and give it a budgets row
- A new `GET` route => add its row to `budgets.toml`, and open no second transaction in its session check; `tests/test_statement_budget.py` fails any route without a row
- A fake agents-service in a test => answer ids in the shape Reviews issues (`TMP-<n>` for a tool module), or a prefix read of seed ids passes against the fake and reopens live reviews
- Code that drops a module's baseline => drop it only when `_runs_as_published` holds (every field of every operation, minor ones too), or a staged header or timeout reaches calls with no publish
- A major part of an operation that `REVIEWED` does not list (a code tool's new secret or binding) => compare it with the published copy in `_differs_from_published`, or a minor edit saved after Security returns the version publishes it with no review
- A store change (tables, repositories, migrations, queries) pushed after `make ci-local` alone => ci-local lists `store-mssql` as skipped, so run `deploy/database/mssql_remote.sh test services/tools-service -q <tests>` before the push
- A reset box's sample team ends in 422 "is not a tool this team may use" => read `~/box/sample-team.log` from the top: the first `FAIL bank module ... ConnectError` is the cause, the fake bank's 30-day certificate in `.run/fake-bank` expired and tools-service refuses it as the CA. `fake_bank` replaces only a missing or expired certificate, because tools-service reads the CA file once at boot; renewing with under 7 days left happens only through box setup, which restarts the stack with it (`renew_bank_certificate` in `scripts/box-setup.sh`; `test_fake_bank.py`, `test_box_restart.py`)

## Reference docs

| Doc | Covers |
|---|---|
| [docs/services/tools-service/overview.md](../../docs/services/tools-service/overview.md) | What is built: registry, egress, import, secrets, accounts |
| [docs/services/tools-service/design.md](../../docs/services/tools-service/design.md) | Design |
| [docs/design/tools/tool-system.md](../../docs/design/tools/tool-system.md), [mcp-server.md](../../docs/design/tools/mcp-server.md) | Proposed extensions |
| [docs/architecture/tool-lifecycle.md](../../docs/architecture/tool-lifecycle.md) | A tool from import to call |
| [docs/usecases/tools-service/](../../docs/usecases/README.md) | 39 use cases |
| [openapi.json](openapi.json) | The API; `openapi-untyped.txt` lists the untyped operations still allowed |

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [layers and ownership](../../docs/architecture/standards/layers.md) (`LY1` to `LY10`), [API contracts and models](../../docs/architecture/standards/api-and-models.md) (`AP1` to `AP7`, `MD1` to `MD4`), [data access](../../docs/architecture/standards/data-access.md) (`DA1` to `DA13`), [tenant isolation and access](../../docs/architecture/standards/tenancy-and-access.md) (`TN1` to `TN5`, `AC1` to `AC5`), [errors, logging and observability](../../docs/architecture/standards/observability.md) (`OB1` to `OB6`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
- A use case reading `GET /v1/tools/{name}` with a service token => mint it with `scopes=["tools:view"]`, or the read answers 403 and `data()` returns None
- A migration's revision id over 32 characters => the version table column refuses it at upgrade; keep ids short
