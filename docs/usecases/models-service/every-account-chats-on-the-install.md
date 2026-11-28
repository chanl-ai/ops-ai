# Every account chats on the install's shared default model

Status: draft. Id: `uc-952`. Service: `models-service`. Layers: api, ui, sdk.

Short title: Every account chats on the install's shared default model

## Story

As the person who runs an install with several accounts, I want every account to chat on the install's model from its
first day, and an account that brings its own model to replace it, so that nobody has to set a model up before chat
answers and nobody can read the install's endpoint or key.

## People

| Person | Role | Does what |
|---|---|---|
| Wanjiru Kamau | Owner of the install's own account (`local`) | Holds the install right: reads the shared default's endpoint and changes it |
| Birch Admin | Account admin (Security team) of the account `birch` | Reads Connections, makes no model of its own, later picks its own default |
| Birch Builder | Builder in `birch`'s Operations team | Chats on an agent that names no model |
| Alder Admin | Account admin of the account `alder` | Picks its own default model, then goes back to the shared one |

## In this example

In this example the fake OpenAI is the install's model: models-service is started with `OPENAI_API_BASE`,
`OPS_PROVIDER_MODEL_ID=fake-chat` and `OPS_PRICES` for `default`, in multi mode with public sign-up off. `birch` and
`alder` are written by platform-service's seed command and have no connection or alias of their own. A second fake that
answers only Alder's key stands for Alder's own model.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A member of an account with no model of its own chats, and the install's model answers | api | 1 | 1 |
| S2 | An account never reads the install's endpoint, region or key name, and a missing shared key says only that the install's model is not set up | api | 2 | 2 |
| S3 | An account's own default wins for it alone and cannot be bound to the shared connection; deleting it brings the shared one back | api | 3 | 3 |
| S4 | Shared calls are priced and stop at the calling account's budget | api | 4 | 4 |
| S5 | An admin sees the shared default in use, then replaced, and an error loading it leaves the page | ui | 5 | 5, 5a |
| S6 | The install's Owner alone sees the endpoint, and a member has no Connections page | ui | 6-7 | 6, 7 |
| S7 | The SDKs and the command line carry the shared flag and the redacted read | sdk | 8 | 8, 8a, 8b |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The fake provider | `services/models-service/scripts/fake_openai`, started by the script |
| More than one account | platform-service's seed command (`python -m ops_platform.seed`) with one file per account, started by `docs/usecases/lib/shared_default.py` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | A builder of `birch` makes an agent that names no model and tests it | 200, the fake received the call, and `birch`'s call log row has `servedByShared` true |
| 2 | `birch`'s admin reads connections, aliases, versions, knobs, keys and the call log; asks for the install scope on providers, keys, and a key's check and models; then the holder removes the shared key and `birch` calls again; a call arrives as tenant `_install` | No reply holds the endpoint, region or key name; the install scope answers 403; the call answers 503 `shared_model_unavailable` saying the install's model is not set up; the reserved caller answers 400 `tenant_required` |
| 3 | `alder`'s admin connects its own endpoint and key and makes `default`; `alder` calls; it tries to bind an alias to the shared connection; `birch` calls and lists aliases; `alder` deletes its `default` and calls again | `alder`'s call reaches its own endpoint; the bind is 404 `provider_not_found`; `birch`'s call reaches the shared endpoint and its list shows `default` as shared with no connection name and nothing of `alder`'s; the delete is 204 and the next call reaches the shared endpoint |
| 4 | `birch` calls `assistant` (no price) on the extraction key, then calls `default` until its budget is spent | `assistant` answers 422 `no_price`; each row costs more than zero under `birch`; the call after the budget answers 429 `tenant_budget_exhausted`; `alder`'s rows on that key do not change |
| 5 | `birch`'s admin opens Settings, Models, Connections at 1440 and 390; makes its own default; reloads; the shared read fails | The card says In use with no setup card and no endpoint, nothing clips at 390; then it says Replaced by your own default; on the error the card says Try again and the account's own connection still shows |
| 6 | The install's Owner opens Connections | The endpoint and a Change button show |
| 7 | `birch`'s builder opens Connections | The page says only an admin sees connections, with no shared card |
| 8 | The Python SDK, then the command line, list aliases and read the shared default as `birch`'s admin and as the Owner; the two SDKs' generated types are read | `default` carries `shared` true; the admin's read has `status` `in_use` and no `baseUrl` or `keyRef`; the Owner's read has the endpoint; both generated `ModelAlias` types name `shared` |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `models-service/scripts/test-uc-952-api.py` | written, not yet passing |
| ui | `models-service/scripts/test-uc-952-ui.mjs` | written, not yet passing |
| sdk | `models-service/scripts/test-uc-952-sdk.py` | written, not yet passing |

## Non-vacuous check

Step 1 fails when the gateway looks up the account's own scope only. Step 2 fails when the shared read returns the
stored row or the missing-key message names the key. Step 3 fails when the shared scope is looked at first, or the bind
refusal is dropped. Step 4 fails when the row is written in the shared scope or the shared alias is priced at zero.
Step 5 fails when the setup card stays beside a shared default. Step 8 fails when the SDKs are not regenerated.
