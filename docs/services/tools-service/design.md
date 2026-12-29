# Tools service design

Status: current, checked against the code on 2026-11-18, for app accounts and the one executor, MCP sign-in, mock answers and the MCP server.

A tool call resolves through the registry, passes the gateway's checks, signs in through its module's account for the
run's environment, and goes out through the egress client. This page follows one call through those steps, then lists
the API, the data and the sequences behind them. What the service owns, how to run it and what is not built are on the
[tools service](overview.md) page.

## Flow

| # | Step | Where | State |
|---|---|---|---|
| 1 | A run calls `POST /v1/calls` with its `runContext.environment`: live runs and chats live, test runs and test chats test, and what a chat starts (a helper agent, a workflow) as the chat; absent is test | agents-service `activities/gateway.py` | built |
| 2 | Registry, schema, OPA, approval token, rate limit, check before sending | `app.py` | built |
| 3 | The executor asks `Authenticator.prepare` for the module's connection: refused unless the module's address is the connection's system address (scheme, host, port); then the strategy for its auth kind adds headers, query values or a client certificate for the environment | `auth/__init__.py` `STRATEGIES` | built |
| 4 | A kind that holds a token gets it from `Tokens`: the stored one while fresh, else a refresh or a client-credentials fetch through the egress client, one at a time per token row and with no database lock held | `auth/tokens.py`, `store/connections.py` | built |
| 5 | The request goes out through the egress transport; a client certificate gets a pool of its own | `egress.py` | built |
| 6 | A read answered 401 is sent once more with a new token; a write is not (`AUTH_EXPIRED`) | `executor.py` | built |
| 7 | Every value resolved joins the scrub set; the call log keeps environment and connection | `executor.py`, `store/calls.py` | built |
| 8 | An MCP server's sign-in found from its 401 and metadata, issuer checked, run as the authorization code strategy with the server as `resource`; the MCP path signs in through the same authenticator | `auth/discovery.py`, `executor.py` | built |
| 9 | A call that says test answered from the operation's first matching mock answer, else its default, before step 5: error status, delay or timeout as a real answer would give them; a live call, and a call naming no environment, never | `executor.py`, `mocks.py` | built |

## Screens

The console shows this service through the Connected apps menu: the catalog, each App's page with its Accounts, Credentials, My
accounts and Tools. [Apps](../../guide/apps.md) describes each screen; the earlier wireframes of separate connection
screens were retired with them.

## API

| Method and path | Does | Who may | File | State |
|---|---|---|---|---|
| GET `/v1/connection-kinds` | Each auth kind with its fields (secret or plain, required, advanced, choices, default), the fields every account has (`common`: the system address its credentials are bound to) and the client certificate fields | signed in | `connections/routes.py` | built |
| GET `/v1/apps` | The team's app cards: each app's default account, its sandbox account, its state, and a plugin's details | signed in | `apps.py` | built |
| POST `/v1/apps` | A custom app as its first account: by name with an auth kind, or an MCP server by its address (sign-in found from the server, client registered when offered and none given) | connections.manage | `apps.py` | built |
| GET `/v1/apps/{app_id}` | One app's page: card, accounts (default first, sandbox marked), the caller's own sign-in, tools, skills, latest calls | signed in | `apps.py` | built |
| PUT `/v1/apps/plugin:{id}/team` | A plugin's team switch and settings; the first turn-on makes the default account | connections.manage | `apps.py`, `plugins/routes.py` | built |
| POST `/v1/apps/{app_id}/accounts` | Another account of the app: a test account, or another named one | connections.manage | `apps.py` | built |
| GET · PATCH · DELETE `/v1/apps/{app_id}/accounts/{id}` | An account's settings, which secret parts are set, who signed in, activity; name, sign-in, sandbox flag, settings and secret parts (409 on a stale revision); delete refused 409 `connection_in_use` | view; manage | `connections/routes.py` | built |
| POST `…/accounts/{id}/sign-in`, `…/sign-in/complete`, `…/sign-out`, `…/test`, `…/test-credential`; PUT `…/default` | Authorization code with PKCE S256 (once, ten minutes, the same person); forget the token; Test connection; an admin's Test with my account; the caller's default account | connections.manage, or own | `connections/routes.py` | built |
| GET `/v1/me/accounts`, PUT `/v1/me/accounts/{id}/credentials`, DELETE `/v1/me/accounts/{id}` | The caller's own sign-ins and keys | own | `connections/routes.py` | built |
| GET · POST `/v1/app-credentials`, PUT `…/{id}/secret` | The team's own OAuth clients, one row each | connections.manage | `apps.py` | built |
| POST `/v1/tool-modules/discover` | An MCP source with `connectionId` lists the tools with the connection's token; without sign-in, 400 `sign_in_required` | tools.create | `modules/routes.py` | built |
| POST `/v1/tool-modules/discover`; GET `…/discoveries/{id}/operations`, `…/discoveries/{id}/names` | A discovery is stored 24 hours for the person who asked (and the module named by `moduleId`) without headers, and answers its id, meta and `operationTotal`; its operations are paged with `search`, `group` and `access` facets, `added` and `addedTotal`, and `names` answers every matching name not on the module for select-all; anyone else gets 404 | tools.create; tools.view | `modules/routes.py`, `store/discoveries.py` | built |
| POST `/v1/calls` | `runContext.environment`, the kind of run (test or live; absent is test): a test run uses the app's test account when it has one | service token | `app.py` | built |
| GET `/v1/executions` | Each row adds the run's `environment` and the `connectionId` of the account it signed in with | signed in | `modules/routes.py` | built |
| GET `/v1/secrets` | Each row adds `connectionId`; rotate, scope and delete of a connection's part are 409 `connection_secret` | as before | `secrets/routes.py` | built |
| GET · POST `/v1/tool-modules/{id}/operations/{op}/mocks`, PATCH · DELETE `…/mocks/{mockId}` | An operation's mock answers in test: name, match, status, body, headers, delayMs, timeout, default | tools.view; changes tools.edit | `mock_routes.py` | built |
| POST `/mcp/{team}` | MCP over streamable HTTP, stateless: `tools/list` gives the team's published reads with schemas and `readOnlyHint`; `tools/call` runs one gateway call (the function `POST /v1/calls` calls) as a test run; a write is refused without a person; the log row keeps `channel` mcp and the client's name | API key or person token of the team, `tools.run` | `mcp_server.py`, `gateway_calls.py` | built |
| GET `/v1/executions` | Each row adds `channel` (api or mcp) and `clientName` | signed in | `modules/executions.py` | built |

## Data

All in tools-service's own chain (`tools_0028_connections`), every table keyed by `tenant_id`. `tool_modules.connection_id` points at `connections.id` with no foreign key, as it did when connections came from the seed.

| Table | Holds | Guarantee | State |
|---|---|---|---|
| `connections` | One account: its app (`app_id`), whether it is a sandbox, name, auth kind, owning team, plain settings and each secret field's `tool_secrets` name, the OAuth client it signs in with, status and what the system refused, revision (`tools_0062` folded the per-environment rows in) | Written only against the revision read (CAS) | built |
| `connection_tokens` | Access and refresh tokens (ciphertext), expiry, scopes, account, rotations; `person_id` '' for shared | Primary key (tenant, connection, person); a refreshed token is stored only against the rotation it replaced (CAS), with no lock held during the token request; a caller that loses reads the winner's token | built |
| `oauth_states` | A sign-in in progress: state hash, person, PKCE verifier (ciphertext), redirect, expiry, used | Taken once by its person and connection before it expires; expired rows pruned on each new sign-in | built |
| `connection_audit` | Created, changed, secret set, signed in or out, refresh failed, deleted: names only | Written in the change's transaction; grows with people's changes, not with calls | built |
| `tool_secrets.connection_id` | Marks a connection's secret part | Changed only through the connection | built |
| `operation_mocks` | Mock answers per operation name and environment, in order, one default (`tools_0029`) | A new default clears the old one in the same transaction | built |
| `gateway_calls.environment`, `.connection_id` | The kind of run and the account each call signed in with | Written with the call's row | built |

## Sequences

### A call that refreshes a token

1. agents-service: `POST /v1/calls`, `environment: live`
1. The registry picks the account (`records.account_for`: a live run never a sandbox one); gateway checks pass; `Authenticator.prepare` reads it
1. `Tokens.access`: read the token; inside 60 s of expiry, POST the token address with the refresh token (egress client, no lock held); store the new tokens against the rotation read, or read the winner's
1. Send with `Authorization: Bearer`; on 401 for a read, step 3 again for that token only, then send once more
1. Scrub every token and secret value from the answer; log environment and connection

### Signing in once with the team's account

1. Console: `POST …/sign-in {environment}`; the service checks the sign-in address is on the allow-list, stores the state hash and the encrypted PKCE verifier for ten minutes
1. The browser goes to `authorizeUrl`; the person signs in; the system sends the browser to the console's return page with `code` and `state`
1. Console: `POST …/sign-in/complete {state, code}` under the same person's token; the state is taken once
1. The service exchanges the code with the verifier through the egress client and stores the tokens; status working; activity names the account
