# Models service

Status: current, checked against the code on 2026-11-25. Built: a provider registry (OpenAI, Anthropic, Google Gemini, Azure OpenAI, Amazon Bedrock, any OpenAI-compatible URL), a model catalog with each model's knobs, aliases, keys with budgets, completions and embeddings with a call log. Not built: the admission check before a thread opens; Bedrock and Gemini are **unverified** against real accounts.

The models service is the one way out for model calls. Every service that needs a model calls one OpenAI-compatible
endpoint here with its own model key; the service checks what that key may still spend and which data it is cleared
for, picks the provider behind the alias it asked for, and records each call without its prompt or answer. Workers
hold a model key, never a provider's credential.

## At a glance

| Item | Detail |
|---|---|
| Owns | Provider connections and the account's provider keys, model aliases and their versions, model keys with budgets and spend, the call log, conversation and run budgets with their reservations, the replay record |
| Port | 8730 |
| Code | `services/models-service` (`ops_models`), with `ops_metering` for cost |
| Database | Own migration chain (`alembic_version_models`, `services/models-service/migrations`). Tables: `provider_connections`, `provider_keys`, `model_aliases`, `model_keys`, `model_key_tenants`, `model_key_spend`, `model_call_log`, `model_calls_untenanted`, `model_budgets`, `model_budget_reservations`, `model_replays` |
| Isolation | Tenant rows are read as `ops_models_tenant` (`services/models-service/src/ops_models/store/provider_keys.py:26`); tests `services/models-service/tests/test_call_log_rows_isolated.py`, `test_provider_key_rows_isolated.py`, `test_model_key_share_rows_isolated.py` |
| Secrets it holds | The account's provider keys, sealed with `OPS_SECRETS_KEY`, which must be set outside dev (`services/models-service/src/ops_models/__main__.py:84`), and never returned. Model keys are stored only as a hash; the secret is shown once at issue and at rotation |
| Calls out to | The model providers a connection names, over HTTPS: OpenAI, Anthropic, Google Gemini, Amazon Bedrock, an Azure OpenAI resource or any OpenAI-compatible endpoint (vLLM, Ollama, LiteLLM, a gateway); the fake OpenAI in dev. No other Ops AI service |
| Called by | agents-service for every agent turn, kb-service for embeddings and its AI steps, documents-service for model reads, tools-service for the check before sending; each on its own key (`scripts/stack.sh:132`, `:194`, `:206`, `:211`) |
| Events | None sent or received |
| When something is down | An unreachable or failing provider is answered with its own code and logged as an `error` row ("Provider failures" below); a refusal is never retried here |
| Design | [ADR on the AI gateway](../../architecture/decisions/ai-gateway.md) |
| Routes | API reference tab, HTTP API › Models (internal), built from `services/models-service/openapi.json`; `make -C services/models-service openapi-check` fails when it drifts, and every test checks each JSON response against it (`ops_service_kit.contract`) |

```mermaid
flowchart LR
  caller[Service with a model key] --> gate[Key status, budget, rate, alias, clearance]
  gate -->|refused| log[(model_call_log)]
  gate --> provider[Provider behind the alias]
  provider --> cost[Cost from the alias version's price]
  cost --> log
```

## Run and test it alone

| Task | Command |
|---|---|
| Serve on :8730 in the foreground | `make -C services/models-service run`; on the stack, `make restart SVC=models` |
| Apply its migrations | `make -C services/models-service migrate` |
| Tests on a scripted provider (no real model calls) | `make -C services/models-service test` (`T=` names files) |
| Lint, strict types, tests and the OpenAPI gate | `make -C services/models-service verify` |
| Regenerate `openapi.json` | `make -C services/models-service openapi` |
| The agents path through it end to end | `make usecase-test UC=uc-028`; provider failures and a rebind, `UC=uc-060` |

## How it works

| Part | Detail |
|---|---|
| Provider types | One JSON entry per type in `services/models-service/registry/providers/` (`openai`, `anthropic`, `google`, `azure-openai`, `bedrock`, `openai-compatible`, `scripted`), plus any in the folder `OPS_MODELS_PROVIDER_REGISTRY_EXTRA` names, read at start-up (`ops_models.registry`). An entry names its adapter (`openai-compatible`, `azure-openai`, `bedrock`, `scripted`: `ops_models.providers.ADAPTERS`), its default base URL, its connection fields as a small JSON Schema (each field stored in a connection column, `x-column`, or a secret, `x-secret`) and how its models are listed. An entry naming an adapter no code registers, or using a schema keyword nothing reads, stops start-up. `GET /v1/models/provider-types` lists them for the add dialog. An entry also names the provider LiteLLM sends its chat calls as (`litellmProvider`, `openai` when left out): a connection whose address has the scheme, host and port of that entry's own base URL is sent in that provider's own API, whatever its type, and any other address in OpenAI's chat completions form. Anthropic's entry names `anthropic`, so a connection to `https://api.anthropic.com` is called through Claude's Messages API, where LiteLLM fits a forced tool and an answer form to what the model takes. A new provider is an entry, with no code. OpenAI and Gemini are called through their OpenAI-compatible chat APIs with a bearer key; Bedrock through its OpenAI-compatible chat API with each request signed (SigV4) by the connection's access key pair, saved as one provider key holding `accessKeyId` and `secretAccessKey` (**unverified** against a real account) |
| Model catalog | `services/models-service/catalog/models.json`, written by `make -C services/models-service catalog-sync` (`scripts/sync_catalog.py`) from models.dev with LiteLLM filling prices and limits, `catalog/model_facts.json`, kept by hand, and `catalog/knobs.json`. `model_facts.json` holds facts the sync does not write, each with the page it was read from: a model newer than the snapshot, and whether a model takes a forced tool (`forcedTool`) or an answer schema of its own (`answerSchema`). Those two are given to LiteLLM at start-up for the models that state them; a model that states neither keeps what the list LiteLLM ships with says. A Claude model is added here with its facts: without them, and with no row in LiteLLM's list, an answer form goes out as a forced tool. The snapshot holds each model's facts only (output limit, whether it takes a temperature, its reasoning options); the knob table holds which knobs each provider takes with their ranges and defaults, which knobs need a temperature, and which knob each models.dev reasoning option is. Each model's knobs are built from the two when read, so an edit to the table changes them without a sync. Neither is read from the network. `GET /v1/models/providers/{id}/catalog` lists a connection's catalogued models with context, output limit, prices and knobs; `GET /v1/models/aliases/{name}/knobs` answers a JSON Schema of only the knobs the alias's model takes (temperature, top p, top k, longest answer, thinking budget, thinking effort), each with its range and catalog default; a model the catalog does not hold gets temperature, top p and longest answer with no range. A model whose facts say it takes no temperature (OpenAI's gpt-5 family, o3) offers none, and a call that sets one is fitted without it |
| Alias users | The alias list and an alias's versions carry `usedBy` for a person: how many agents name the alias, asked of agents-service once per page (`GET /v1/model-alias-uses` on `OPS_AGENTS_URL`, `ops_models.alias_users`). Null for a service caller, without that setting, or when agents-service does not answer |
| Knobs on a call | One rule (`ops_models.catalog`): on every completion each knob is read by its name (as agents-service sends a saved setting) or by its request field, and sent under the field its provider reads, with what goes beside it and the value at which it is off, all from `catalog/knobs.json`. A knob the alias's model does not take is left out, a number is clamped to the model's range (a thinking budget under the model's minimum is raised to it), and a choice the model does not list is left out; a model not in the catalog gets every knob as sent. agents-service refuses a save whose settings break the alias's knobs (422 `model_setting_invalid`), and the gateway still fits each call, since an alias can move to another model |
| Provider connections | An account's own: each row carries its tenant, held to it by the database (`ops_models_tenant`, models `20261128_0015`), and a name unique within the account. Another account's connection answers 404 on every route (list, catalog, rebind, an alias bound to it, a completion or embedding through one), as an unknown id does. Of any registry type, listed and added by an install's scripts (service token, as the tenant it names) or an account admin on Settings > Workspace > Models > Connections (settings.manage), which builds its form from `GET /v1/models/provider-types` and tests the saved key. A connection stores a credential's name (`keyRef`); the value is the account's model provider key of that name, which an account admin saves on Settings > Workspace > Models > Connections (`/v1/provider-keys`, sealed in `provider_keys`, never returned). A call through a connection whose key is not saved is refused 503 `provider_key_missing`. In dev, `OPS_MODEL_PROVIDER_KEYS` answers behind a saved key |
| Aliases | An account's own, like its connections (models `20261128_0015`): a name is unique within the account, and every account names its chat alias `default`. A completion resolves the alias in the account `X-Tenant-Id` names; an account with no such alias gets 404 `alias_not_found`, never another account's. In dev every account gets `bank-standard`, `bank-reasoning`, `bank-embed` on its own scripted connection and `default` on its own `openai-local` when `OPS_MODELS_FAKE_OPENAI_URL` is set: the install's account at start, each account after it when platform-service reports its first team (`team.created`, `POST /v1/platform-events`). Outside dev an account admin chooses the chat model (`PUT /v1/models/chat-model`) before the account's first chat. Versions are immutable; the newest current version serves. Each version names its provider model, its cleared sensitivity (public < internal < confidential < restricted), whether it is cleared for images and files (`images`, off unless set, models 0006) and its price per million tokens: input, output and, optionally, input the provider reads from its cache (`cachedInputPerMillion`) or writes to it (`cacheWritePerMillion`); with neither, those tokens cost the input price. A new version that leaves a cache price out keeps the serving version's when both are on the same model; on another model it takes LiteLLM's list price when it takes the catalog's input and output prices, and none when the writer gives its own. A cached price above the version's input price is refused 422 `cached_price_above_input`, also when only the input price moves below a kept one; a cache write price above the input price is accepted, since providers bill a write above the input (`ops_models.cache_prices`). Start-up writes the install's shared aliases by the same rule from `OPS_PRICES`, whose entries may give `"cachedInput"` and `"cacheWrite"` beside `"input"` and `"output"`; an entry that gives neither digests as it did without them, so that install's next start writes no new version; a version a start writes because another setting changed keeps the cache prices the alias holds on the same model, an admin's included; start-up writes no cache price on the embedding alias, which gets a version only when it is new or its model changed; and a cached price above the entry's input price is left out with the log line `shared_default_cached_price_left_out` (test: `tests/test_staging_real_model.py`). An evaluation run's cost (agents-service) is priced from the same entries at `input` and `output` alone, so it counts cached text at the input price and can read higher than the call log |
| Keys | One per identity: `agent:<id>`, `workflow:<id>`, `user:<email>`, `purpose:<name>`, with a budget, spend, a calls-per-minute limit, an expiry and a status. Only a hash of the secret is stored; it is shown once at issue and at rotation |
| Rotation | `POST /v1/models/keys/{id}/rotate` issues a new secret and keeps the previous one valid for the overlap (`OPS_MODEL_KEY_OVERLAP_SECONDS`, 900 by default) |
| Spend ceilings | From what the call log records, before each call: a key's `daily_cap` (models_0011) stops its calls for the rest of the UTC day once its spend since midnight reaches it (429 `daily_spend_cap`; kb-service's key starts at `OPS_KB_AI_DAILY_CAP`, $50); a caller's `X-Run-Spend-Cap` with `X-Run-Id` stops that run's calls once the run's recorded spend reaches it (429 `run_spend_cap`) |
| Holds on in-flight calls | Before the provider is called, each call is held at the most it can cost: its prompt (3 characters to a token) plus its reply limit, which is the request's `max_tokens` after the catalog has fitted it to the model, or 4,096 tokens when none is sent, with every prompt token at the higher of the version's input price and its cache write price. The hold counts against the key's budget, its `daily_cap`, the run's `X-Run-Spend-Cap` and a per-tenant share, with what is already spent, so a call that could pass a set cap is refused up front with the cap's own code and two calls that each fit alone cannot both pass. The hold is rows of `model_key_spend` with periods `hold:k:`, `hold:r:` and `hold:t:`, written under a lock on the key's `holdlock` spend row; it is deleted in the settle's transaction, or when a call breaks, and an admission deletes holds older than 10 minutes (`HOLD_TTL`) that a dead process left. Tests: `tests/test_spend_holds.py`; use case uc-955 |
| Admission | `POST /v1/models/admit {keyId, alias?, estimatedTokens?}`: 200, or 429 `key_budget_exhausted`, 403 `key_expired`, `key_revoked`, `key_not_registered`. An unregistered identity is refused: every caller that spends needs a key |
| Completions | `POST /v1/models/chat/completions`, OpenAI's request and response shape so OpenAI clients call it with a base URL of `/v1/models`. Authenticated by the key's secret, with optional `X-Data-Sensitivity`, `X-Run-Id`, `X-Step-Id`, `X-Thread-Id`, `X-Request-Hash`. Checks in order: key status, expiry and budget, rate limit, alias, cleared sensitivity, then image clearance: a request with any content part that is not text (an image, a file, or a kind not yet named) is refused 403 `images_not_cleared` by a version not cleared, and every call row counts those parts (`images`); then the provider call, the cost from the alias version's price (`ops_metering`) and the spend. `stream: true` answers SSE chunks; `tools` reach the provider and `tool_calls` come back, whole or as deltas. Refusals use the platform error envelope, which OpenAI clients read as `error.code` |
| Embeddings | `POST /v1/models/embeddings`, OpenAI's request and response shape: `{model, input, dimensions?}` with one text or up to 2,048. The reply's `model` names the model that served the alias (`<connection type>/<model id>`, for example `scripted/scripted-embed`), so a caller storing vectors sees a new version on another model as a new vector space. Only an alias of kind `embedding` serves it, and a chat alias is refused 400 `alias_kind_mismatch` (so is an embedding alias on the completions route). Every check a completion passes runs in the same order through one gate (`open_gate` in `ops_models/app.py`), and the call writes one call-log row with its input tokens and no output tokens. The scripted provider answers deterministic unit vectors at the width asked (1,536 when none is named), hashed from each text's distinct content words, lightly stemmed (`ops_service_kit/scripted_vectors.py`). A score is 0.25 + 0.75 x word overlap: a page-sized passage holding most of a question's words scores about 0.5, and unrelated text 0.25, under every base's meaning floor, so the meaning lane returns passages on staging, CI and the local stack. Vectors stored before this scoring keep the same model name and are not re-embedded; rebuild a base to compare like with like |
| Azure OpenAI | An `azure-openai` connection names the resource's endpoint (no path), an `apiVersion` (`v1`, or a dated version from 2024-10-21 on, the first GA whose streams carry usage) and, optionally, the `region` it runs in; an alias version's model id is the deployment. The key goes in the `api-key` header to `{endpoint}/openai/deployments/{deployment}/chat/completions?api-version=…`, or to `{endpoint}/openai/v1/chat/completions` with the deployment as `model` for `v1`. Azure's filter annotations (a first stream frame with no choices, `content_filter_results`, a choice with no delta) are dropped, so callers see OpenAI's shape. Every answer's `x-ms-region` is recorded as `observedRegion`, written only when it changes; one that is not the connection's region (compared lower case, spaces removed) still answers, and its call log row (`ok`) carries the reason `answered from <region>, expected <region>`, which the connection list shows as `regionMismatch`. A stream that its caller closed or the provider broke carries that as its reason instead, so not every `ok` row from another region names the region (2026-10-31: warn only; a per-connection refuse option waits for a real resource). One rule checks the values for the route and the install settings (`ops_models.connection_settings.azure_openai_problem`), refused 400 naming the field |
| Data residency | The region check sees the resource's region only. Global and Data Zone deployments may process a request in another region of their geography; a Standard (regional) deployment keeps it in the resource's region. The header's spelling (`Sweden Central`) is from Azure's documentation and the fake, **unverified** against a real resource |
| Install settings | Read by models-service alone (`ops_models.connection_settings`), so no other service fails over them. OPENAI_API_BASE (or OPENAI_BASE_URL) alone, or OPENAI_API_TYPE=openai, is an OpenAI-compatible endpoint with a bearer key (vLLM, Ollama, LiteLLM, a gateway, api.openai.com); OPENAI_API_TYPE=azure makes it an Azure endpoint and needs OPENAI_API_VERSION, with OPENAI_API_REGION optional. Only a combination that cannot work stops models-service, naming the variable: Azure without its endpoint or api-version, an unknown type, a base that is not a URL. `make up` makes or repoints connection `openai-local` from them when a model is named or an alias of it calls an older server (key name `stack-<host>-<hash>`; set OPENAI_API_TYPE=openai when the endpoint takes OPENAI_API_KEY); an install runs `deploy/fly/connect_model.py`, which takes them as defaults. Unset, nothing changes. The agents kernel's direct path reads only OPENAI_API_TYPE, to refuse an Azure key |
| Budgets | A conversation's, run's, step's, group's, eval run's or draft's caps on cost, calls and tokens (`model_budgets`), created with `PUT /v1/models/budgets/{id}` and read with `GET` or `POST /v1/models/budgets/query` by a service token holding `models:budgets`, held to the token's tenant. A call names one to four in `X-Budget-Id` with `X-Replay-Key` and `X-Tenant-Id` (embeddings name only the budget). Last in the gate, before the provider is called, the call reserves its estimate (prompt tokens at about four characters each, plus `max_tokens` or `OPS_MODELS_RESERVE_OUTPUT_TOKENS`) on each, in id order, with one conditional update per budget that names the room it needs, so two calls at once cannot both take the last of it (`ops_models.store.budgets`). A budget that cannot cover it answers 429 `budget_reached` with `{budgetId, limit, spent, cap}`, an id the tenant does not hold 404 `budget_not_found`, and the budgets reserved before it are given back. The settle moves each reservation to the actual cost in the transaction that charges the key; a provider failure, or a stream the provider breaks before it reports usage, gives it back. A stream its caller closes is charged for what it used, however that compares with the reservation: the provider's usage when it reported one. Else the input is the provider's count at the start of the stream (Claude gives one, its cached parts charged at the cache prices), or LiteLLM's token count of the request as sent (tools included, a sound left out), and the output is LiteLLM's count of the text written so far, text the reply does not show included; thinking is not counted when the reply is closed during it. Its call-log row is `ok` with reason `client_closed`. A caller who leaves before the provider has answered a stream, or a whole reply sent without a replay key, ends the provider's call at once and is charged by the same rule: the row holds the count of the request as sent, and 0 output tokens, or the count of text the provider wrote that the reply does not show; what the model had thought or written unseen is not known, so the provider may bill more than is charged here, or less, when it bills nothing for a call that was cut. When the provider has no request of the call at that moment, since the connection is still being made or a failed attempt has not been followed by the next, nothing is charged: the row is `error` with reason `client_closed`, as is the row of a scripted model's reply cut short, since that model asks no provider. A call that goes by OpenAI's Responses API (GPT-5.4 or later given function tools with reasoning on, as an agent's calls are, or a model served only there) does not tell when its connection is made, so it is charged for its input from the start of each attempt. A whole reply under a replay key runs to its end when its caller leaves, is charged as any reply and is recorded: once it has ended, the same request again is answered from the record. One that comes while it is still under way is a new call, checked and charged as one. An embedding runs to its end and is charged by the provider's count. The provider's stream starts closing before the charge is written, and the charge and the holds do not wait for the close; the request does, and counts as open until it has ended. A stream that a service stop cuts off while it is being sent is charged like one its caller closes. A stream the provider breaks after it reported usage is charged that usage, and its row is `ok` with the provider's code as reason (`provider_unreachable`), so a list of `outcome=error` does not show it. None of the streams and replies cut short here keeps a replay record: the same request again reaches the provider as a new call. A call that a service stop cancels before its reply starts is not charged: its row is `error` with reason `cancelled` and names the model, and the provider may still bill the input and any output it had written. A stop waits for the calls it cancels to end and for charges and releases still being written, as long as a request waits for a database connection, or as long as the process has left when that is shorter (`OPS_STOP_EXIT_WAIT_S` in a process of several services). A charge it cannot wait for is logged with its usage, and so is the number of requests still open (`model_requests_open_at_stop`); the holds then run out by themselves. Past a spent budget, `X-Call-Purpose: closing` is admitted once per replay key without tools and with `max_tokens` forced to `OPS_MODELS_CLOSING_MAX_TOKENS`, and `check` or `judge` up to `OPS_MODELS_CHECK_CALLS_PER_KEY` per replay key, then 429 `check_cap_reached`. With `OPS_MODELS_REQUIRE_BUDGET` on (off by default) an agent, workflow or purpose key without a budget is refused 422 `budget_required` |
| Replay record | Under `X-Replay-Key`, the provider's final answer is kept in `model_replays` for `OPS_MODELS_REPLAY_HOURS`, keyed by the SHA-256 of the request body as sent (keys sorted, `stream`, `user`, `metadata`, `stream_options` and `OPS_MODELS_REPLAY_STRIP_FIELDS` left out), written with the settle. The same request again is answered from it right after the key is authenticated, marked `X-Replayed: true`, as a reply or as stream chunks an OpenAI client reads into the same message, with a call-log row of outcome `replayed` and cost 0. An answer with no text, no tool call and no refusal is replayed only while a later answer is recorded under the same key: a reply that ended on it gets a new answer on Retry, which takes its place in the record. A changed request is a new call. `DELETE /v1/models/replays?prefix=` removes a finished run's records. The one table holding completion text: never listed or logged |
| Replay and reservation upkeep | A replayed answer still passes the rate limit and the alias, kind, sensitivity and images checks; only the spend checks are skipped. The next reserve on a budget gives back its reservations past `expires_at`, and the tenant's next replay record deletes its rows past `expires_at` (`store/budgets.py`, `store/replays.py`) |
| Call log | `model_call_log`, one row per authenticated completion, denials included (plus one `retried` row per attempt LiteLLM retried, see below): key, alias and version, provider model, tokens, cost, latency, outcome and reason, run, step and thread ids, and the caller's request hash. No prompt or completion text. `cached_input_tokens` and `cache_write_tokens` are the input tokens the provider says it read from its cache and wrote to it, both counted in `input_tokens`, 0 when it reported none, and held within the input (reads first) so a count the provider got wrong never prices a call past its input, and no count, the input included, is kept below zero; cost takes the version's cache prices for them. A reply's `usage.prompt_tokens_details` (`cached_tokens`, `cache_write_tokens`) is present only when the provider reported it, a reported zero included, on a reply, a stream's last chunk and a replay; a stream's last chunk through LiteLLM holds the counts as the row does in `prompt_tokens`, `completion_tokens`, `total_tokens` and `prompt_tokens_details`; on a connection called in OpenAI's form it also holds the provider's `completion_tokens_details` (its reasoning count among them) as sent, when the provider reported one, and on a provider's own route (Claude) it does not; any other usage block and LiteLLM's own `cost` are left out on both, and a whole reply and a replay hold no `completion_tokens_details`; a replay's own row logs no tokens (`CacheCounts` in `src/ops_models/providers.py`; tests: `tests/test_cached_tokens.py`). Not established: whether Amazon Bedrock's OpenAI-form endpoint reports cached counts, and whether its `prompt_tokens` holds them; AWS's Chat Completions page does not say, and the adapter is unverified against a real account. The gateway reads that endpoint as it reads OpenAI, so a count reported beside the input instead of inside it would be held to the input and the input would read low. `GET /v1/models/calls?keyId&alias&outcome&threadId` answers one page on the shared list contract (`data`, `pagination`, newest first, then by id) and `byKey`, each key's count and cost over every matching call. With `threadId` it also answers `byRun`: a row `{runId, usage}` per run, where `usage` is the shape a reply's usage has (`StepUsage` in `packages/contracts/src/ops_contracts/chat.py`): the matching calls' count, `inputTokens`, `cachedInputTokens`, `outputTokens` and `cost` with six decimal places, `seconds` and `model` null; summed in the database in the same transaction as the page, with a row whose `runId` is null for the calls that named no run. Without `threadId`, `byRun` is null: runs are not summed over a tenant's whole log (`CallLog.page`; tests: `tests/test_calls_by_run.py`). The sums filter on `thread_id`, which has its own index; no index holds the tenant and the thread together. A row stores 0 for a call whose provider reported no cached count, so a run's `cachedInputTokens` is 0 both when nothing was read from a cache and when no count was reported |

Admin and admission routes take a service token. Provider types, connections, provider keys and reading aliases also take an account admin's token (`settings.manage`); a connection's `secrets` are saved as the provider key its `keyRef` names and never returned. Each account has its own aliases, so two accounts may hold the same name: another account's call through one, its knobs and its versions answer 404 `alias_not_found`, and binding a version to another account's connection answers 404 `provider_not_found`. A completion or embedding that names no account (`X-Tenant-Id`) is refused 400 `tenant_required`. Creating an alias, adding a version and choosing the chat model take the same `settings.manage` cell from the roles matrix, so an account admin changes them and a person without the cell is refused (403 `admin_only`). Builders read an alias's knobs through agents-service (`GET /v1/model-aliases/{name}/knobs`).

`DELETE /v1/models/providers/{id}` deletes one of the account's connections (`settings.manage`), or with
`?scope=install` the install's shared one (`install.manage`). While an alias is served from it, it answers 409
`connection_in_use` naming each such alias and deletes nothing. Otherwise the alias versions already retired on it go
too, and so does its saved key unless another connection signs in with that key, all in one transaction. An alias
write locks the connection it names, so one made during a delete either keeps the connection or is refused 404
`provider_not_found`. A shared connection the install's settings name is made again at the next start.

Services that are not agents call through one client, `ops_service_kit.model_calls`: `ModelCalls.structured` (a
`final_result` answer, with an optional run id, extra message parts such as page images, and a `Usage` it adds the
billed tokens to; tools-service's sending check, kb-service's query rewrite and rerank, documents-service's
extraction), `ModelCalls.embed` (vectors and their tokens; kb-service's index) and `IngestModel.complete` (ingestion's
AI steps, blocking, in a worker thread). A refusal keeps this service's code on `ModelCallError.code`, and an answer in
another shape is `models_answer_unreadable`. A reply this service billed but that holds no answer is refused after
its tokens are counted, each by its own code: `reply_cut_off` (`finish_reason` `length`), `reply_declined` (the model's
`refusal`, kept on `ModelCallError.refusal`, at most 300 characters), `reply_filtered` (`content_filter`) and
`reply_empty`. A call that gets no answer in time is `models_timeout`; the provider timing out behind this service is
its own `provider_timeout`. `structured` takes `max_tokens`, sent as `max_completion_tokens`, and this service
forwards it in the field each provider honours (`catalog/knobs.json`: `max_completion_tokens` for OpenAI and Azure,
`max_tokens` for Anthropic, Gemini, Bedrock and an uncatalogued server); documents-service sends
`OPS_EXTRACT_OUTPUT_TOKENS` (default 8,000), and `OPS_EXTRACT_RETRY_OUTPUT_TOKENS` (default 16,000, never less than one
more than the first ask) on the ask it repeats after a reply ended early. The chat route passes the provider's `length` and `content_filter` endings
and its `refusal` through. No other module names this service's model routes:
`ops_service_kit.standards` fails on one (rule SC1, `make test PKG=packages/ops_service_kit T=tests/test_standards.py`).
Agent turns, and the judge, guardrail and memory steps inside them, go through the agent kernel instead. The environment's one embedding model is `OPS_EMBEDDING_ALIAS` (default `bank-embed`) at
`OPS_EMBEDDING_WIDTH` (default 1,536); a width above 1,998 stops every service at start-up, since no vector index on
PostgreSQL holds it, and one above 1,536 does on SQL Server, whose column is that wide. kb-service spends on its own key, `kb:index` in the dev seed, per tenant.

agents-service is the first caller: with `OPS_MODELS_URL` and `OPS_MODELS_KEY` set, every agent turn comes here on
its agent's alias with agents-service's key (`agents:dev` in the dev seed), and inside a graph run with the thread,
run, step and request hash as headers ([runtime.md](../../architecture/runtime.md#which-model-a-turn-runs-on)).
Use case uc-028 drives the whole path.

## Real or fake model, by connection

Code never chooses between a real and a fake model. An alias names a connection, and the connection's base URL decides
where the call goes. `services/models-service/scripts/fake_openai` is a stand-in OpenAI chat API (`POST
/v1/chat/completions` streamed or not, `GET /v1/models`, no key): with tools offered it answers a tool call from rules
in `<dir>/script.json` (`{"rules": [{"when": "<regex on the user's message>", "tool": "...", "arguments": {}}]}`),
otherwise text naming the agent from the system prompt and the gist of the last message.

A rule can end its reply early, the four ways a real model's reply ends holding no answer, with `"ends"`:

| `ends` | The reply | Ending the kit reports |
|---|---|---|
| `cut_off` | The rule's tool call (or text) stopped at half its length, `finish_reason` `length` | `reply_cut_off` |
| `empty` | No content and no tool call | `reply_empty` |
| `declined` | `message.refusal` holds the rule's `text` (a default sentence when it has none), no content | `reply_declined` |
| `filtered` | No content, `finish_reason` `content_filter` | `reply_filtered` |

`"ends_times": n` ends only the first n matches of a question and answers as written after, so a second ask can
succeed; a rule with `before` counts by the whole conversation. Without it every match ends early. An `ends` the fake does not know stops it at start. It applies to a reply
that is not streamed: a stream carries no refusal field.

| Step | Command or call |
|---|---|
| Start the fake | `cd services/models-service/scripts && uv run --project .. python -m fake_openai .run/fake-openai` (port `FAKE_OPENAI_PORT`, else `port` in script.json, else 8746); it prints the URL to set |
| Script it | `<folder>/script.json` rules turn a prompt into a tool call, including the `final_result` output tool a structured call offers; the committed set is `services/models-service/seed/demo-fake-openai/script.json` (the court order notice's persons and the banker demo's rules); `.run/fake-openai/script.json` is a copy of it: copy it there and restart the fake, which reads the file once at start |
| Seed against it | `OPS_MODELS_FAKE_OPENAI_URL=http://127.0.0.1:8746/v1` on models-service in dev: after `make up` with no model named and no OPENAI_API_* endpoint set, the aliases it points answer from it; one a person pointed at another connection stays there |
| Point `default` at OpenAI | `PUT /v1/models/providers/openai-local {"baseUrl": "https://api.openai.com/v1", "keyRef": "openai"}` with the key saved as `openai` on Settings > Workspace > Models > Connections (or, in dev, `OPS_MODEL_PROVIDER_KEYS={"openai": "<key>"}`), and a new version of alias `default` naming the provider's model. agents-service does not change |
| Point it back at the fake | `PUT /v1/models/providers/openai-local {"baseUrl": "http://127.0.0.1:8746/v1"}` (no `keyRef`) |
| Send agents-service through it | `OPS_MODELS_URL=http://127.0.0.1:8730` and `OPS_MODELS_KEY=mk_dev_agents` (dev seed) on agents-service; it then reads no `OPENAI_API_KEY` |

The base URL includes `/v1`: the provider posts to `<baseUrl>/chat/completions`. A scripted connection cannot be
rebound (409 `provider_not_rebindable`). An unreachable base URL answers 502 `provider_unreachable` and logs an `error`
row.

### Answers in a set form

A caller that asks for an answer in a set form (`response_format`) reads `finish_reason` before the form: a 200 can
come without a whole one.

| `finish_reason` | The answer |
|---|---|
| `length` | Ended before it was whole: cut at `max_tokens`, or, on Claude's route, the model ran out of context (`model_context_window_exceeded`) or the answer broke its schema (`schema_enforcement_failed`). The content can be empty or cut short, and a tool call in it is not run |
| `content_filter` | Refused by the model or stopped by the provider's filter |

On Claude's route the form goes out as Claude's own answer schema for a model the catalog or LiteLLM's list says
takes one, and as a tool the model must call for a model neither list knows. Claude takes no forced tool beside
reasoning, so such a model answers a set form without reasoning until its facts are added to the catalog: the
request's `thinking` and `reasoning_effort`, and the alias's default effort, are left out of that call
(`with_the_answer_form_forced` in `src/ops_models/providers.py`). Three requests are refused 422 before
the call, with nothing sent or held, the message naming the model (`unsendable` in `src/ops_models/app.py`):

| The request | Code |
|---|---|
| Asks for an answer form from a model the lists say takes neither an answer schema nor a forced tool | `answer_schema_not_supported` |
| Forces a tool on a model that takes no forced tool | `forced_tool_not_supported` |
| Forces a tool in the older `functions` and `function_call` form, which Claude's route sends no model | `forced_tool_not_supported` |

### Provider failures

A provider that fails is answered with its own code, which is also the call-log row's reason, and a message that says
what happened and what to do. The message never quotes the provider's body or the connection's address: a provider's
401 can echo part of the key. The console words each code for its reader (`apps/console/src/lib/model-refusals.ts`):
someone who manages settings is told to fix it on Settings > Workspace > Models > Connections, anyone else to ask an admin. The mapping
is `PROVIDER_FAILURES` and `answered()` in `src/ops_models/providers.py`, the one place a provider failure is classified.
On a provider's own route the message of `provider_bad_request` starts with the model's name.

| The provider | Status | Code |
|---|---|---|
| Could not be reached (connection refused, DNS, TLS, or no connection within `OPS_MODELS_PROVIDER_CONNECT_S`, default 5 seconds) | 502 | `provider_unreachable` |
| Did not answer in time, once connected | 504 | `provider_timeout` |
| Refused the account's key (401 or 403) | 502 | `provider_auth_failed` |
| Limited calls on the key (429) | 429, with the provider's `Retry-After` | `provider_rate_limited` |
| Does not have the model: a 404, or a 400 or 404 whose error code is `model_not_found` (OpenAI's word for a model it does not offer or the key cannot use; Azure answers an unknown deployment with a 404). The message says the provider has no such model or the key cannot use it, and sends an admin to the connection and its key. A caller does not retry it: the model is missing the next time too | 502 | `model_not_found` |
| Refused the request as sent (any other 4xx: an unknown setting, a value out of range), or the connection's type is not served | 502 | `provider_bad_request` |
| Failed on its side (5xx), or answered an empty stream | 502 | `provider_error` |

Two refusals come before any provider call: 503 `provider_key_missing` when the account has not saved the key the
connection names, and 404 `alias_not_found`. A caller's own problem is never answered 401 or 403 for a provider's
refusal: those statuses mean the caller's model key or clearance.

### Retries through LiteLLM

An `openai-compatible` connection's whole chat, stream and embedding calls go through LiteLLM 1.108.0, embedded in models-service as a package (`LiteLLMProvider` in
`providers.py`). Azure OpenAI, Bedrock and the scripted provider keep models-service's own client, and nothing
of ours retries. A stream is retried only until its first chunk; a failure after it ends the stream as before, never
sent again, since the caller already has part of the answer. Each call builds a LiteLLM router holding the one deployment the alias serves, discarded after the call, and sends it on an
OpenAI client built on the app's own HTTP client with the account's key, so LiteLLM reads no key from the
environment. A failure is sent again up to `OPS_MODELS_LITELLM_RETRIES` times (default 2). One attempt waits
`OPS_MODELS_PROVIDER_CONNECT_S` seconds (default 5) for the provider to take the connection, and `OPS_MODELS_PROVIDER_WAIT_S`
seconds (default 60) between the parts of its answer, so a stream that keeps sending runs past it. The connect wait is
the same on the client Azure OpenAI and Bedrock use. Every models caller therefore reads a connect slower than 5 seconds
as `provider_unreachable`, where it read `provider_timeout` after 60:

| The provider | Retried |
|---|---|
| 429 | Yes, after its `Retry-After` when that is 60 seconds or less, else after LiteLLM's own backoff |
| 502, 503, or a connection that failed before the request was sent | Yes |
| 500, 504, a read timeout, a connection dropped after sending, an unreadable answer | No: the provider had the request and may be generating and billing it still, so a resend could be billed twice |
| 400, 401, 403, 404 | No |

Only attempts the provider reported it did not process are retried (`_resendable` in `providers.py`, which reads only
that attempt's own failure, not one before it), so a `retried` row records cost 0. That cost is assumed from what the
provider reported, not known: a gateway in front of a provider can answer 502 after the provider started work.

A call has `OPS_MODELS_CALL_DEADLINE_S` seconds (default 240, refused at start unless below
`OPS_MODELS_RESERVATION_SECONDS`) until its answer starts, retries and waits included. A `Retry-After` or backoff longer
than the time left is not waited: the call ends with that attempt's code, a 429 with the provider's `Retry-After`.

A caller that stops waiting sooner says so in the `X-Call-Deadline-S` header, the seconds it has left. The header only
shortens a call: backoff does not wait past it and an attempt waits for its connection no longer than it, so a provider
that never connects is answered `provider_unreachable` inside the caller's wait. A retry starts only when at least
`OPS_MODELS_RETRY_FLOOR_S` seconds (default 1) of the caller's time remain after the backoff, and its connect is cut to
what remains; with less, the call ends with the failed attempt's own code. A value above `OPS_MODELS_CALL_DEADLINE_S`,
zero, negative, not finite or not a number is ignored and logged as `models.call_deadline_ignored`. An attempt the
provider already has is never cut off by it (it may be billed, and its row and replay answer are still written), and a
stream is bounded by it only until its first chunk. `ModelCalls` and `IngestModel` send it from the `deadline` a call
names, less `OPS_MODELS_DEADLINE_MARGIN_S` (default 0.5) for the answer to travel back; a call with no deadline sends none.

When the retries run out the caller gets the code in the table above, and a 429 carries the provider's last
`Retry-After` (90 stays 90). Each attempt that failed and was retried writes a call-log row of outcome `retried`, its
reason the attempt's code, at no cost and outside the key's rate limit, with `attempt_of` naming the call's own row.
The call list and its `byKey` and `byRun` sums read only rows whose `attempt_of` is null, so a call is counted once.
The `retried` rows are written in the transaction that writes the call's own row. An attempt still running when the
deadline ends the call is not retried: the call's row is the 504 `provider_timeout` and every earlier failure is a
`retried` row. A request that carries an `extra_body`, `extra_headers`, `extra_query` or `timeout` field, whatever its
value, is refused 400 `validation_failed` by the request model, for every connection type, streamed or not, before the
gate opens: the message names the field, and the fields an `extra_body` held, and no value. A setting is a field of the request itself, which is where an OpenAI
client's `extra_body` argument puts it. The catalog may still write a setting under `extra_body` for a provider that
reads it there (`catalog/knobs.json`). A request's `metadata` is accepted and not passed on to the provider on a
connection called through LiteLLM, Claude's route included; Azure OpenAI and Bedrock are sent it with the rest of the
request.

A stream through LiteLLM reaches the caller as LiteLLM rebuilds each chunk, which an OpenAI client reads into the same
message. Compared with the provider's own chunks: the usage chunk carries `choices: [{index: 0, delta: {}}]` where the
provider sent `[]`; a chunk holding both content and `finish_reason` is split, the `finish_reason` arriving in a chunk
of its own with an empty delta; null `finish_reason` and `content`, `logprobs` and `system_fingerprint` are left out;
`delta.reasoning` is named `delta.reasoning_content`; `usage` holds only `prompt_tokens`, `completion_tokens`,
`total_tokens` and `prompt_tokens_details`, each zero or more, and the provider's `completion_tokens_details` as sent
when it reported one. On a provider's own route (Claude) the usage chunk carries `choices: []` and no
`completion_tokens_details`. A stream through the Azure or Bedrock adapter does not pass through LiteLLM, and its
usage block reaches the caller as the provider sent it. Other top-level fields the provider adds still reach the
caller. Strands and the openai client read these chunks unchanged; an outside worker that reads raw SSE should take usage from the last chunk that carries it and
the end from the first `finish_reason`.
Use case uc-060 drives this path, including the rebind to a closed port and back.

## Tests

| Failure mode | Test | Watched to fail |
|---|---|---|
| Anyone can read keys or ask admission | `test_admin_routes_are_internal` | |
| A key at its budget spends again | `test_a_key_at_its_budget_is_refused` | Yes |
| Spend never reaches the cap | `test_spend_reaches_the_cap_and_the_next_call_is_refused` | |
| An estimate above what is left is admitted | `test_an_estimate_over_what_is_left_is_refused` | |
| An expired key is accepted | `test_an_expired_key_is_refused` | Yes |
| An unregistered identity or a guessed secret is accepted | `test_an_unregistered_identity_is_refused` | |
| Confidential data reaches an alias cleared for internal | `test_an_alias_not_cleared_for_the_data_is_refused` | Yes |
| A completion logs prompt text, or more or fewer than one row | `test_a_completion_writes_one_metadata_row_and_no_prompt_text` | Yes |
| A rotated-out secret works past its overlap | `test_rotation_keeps_the_old_secret_for_the_overlap_only` | Yes |
| A key exceeds its rate limit | `test_a_key_over_its_rate_limit_is_refused` | Yes |
| An alias version changes in place, or the old one keeps serving | `test_alias_versions_are_immutable_and_the_newest_serves` | |
| A row cannot be tied to the caller's request | `test_a_call_carries_the_callers_request_hash_and_is_found_by_thread` | Yes |
| The OpenAI client cannot parse a reply, streamed or not | `test_a_text_turn_runs_through_the_openai_client` | |
| A tool turn loses its tool calls (scripted, streamed or not) | `test_a_tool_turn_carries_the_tool_call_and_its_result` | Yes |
| An openai-compatible provider never sees the tools, or its calls are dropped | `test_an_openai_compatible_provider_gets_the_tools_and_returns_the_calls` | Yes |
| An unreachable provider is a 500, or a rebind does not move the alias | uc-060 `rebinding openai-local to a closed port fails default with 502 provider_unreachable, saying where an admin checks the connection; rebinding back restores it` | Yes |
| Every provider failure is one generic `provider_error`, the message does not say what to do, or a provider body that echoes the key reaches the answer or the log | `tests/test_provider_failures.py`, one test per row of "Provider failures"; uc-532 step 3 | Yes (all twelve red on the code-less error) |
| An Azure key goes as a bearer token, the deployment URL or api-version is wrong, streamed usage or tool calls are lost, Azure's annotations reach the caller, or an answer from another region goes unrecorded | `tests/test_azure_provider.py`, one test each; uc-605 | Yes (header reverted to Bearer: five tests red) |
| A bad OPENAI_API_* value starts models-service, a plain OPENAI_API_BASE stops it, another service fails on them, or a dev restart keeps an old openai-local | `tests/test_install_model_settings.py`, one test per rule; uc-605 cli | |
| A refusal is retried or reaches the client as something else | `test_a_refusal_reaches_the_client_once`, `test_a_stream_is_refused_before_it_starts` | |
| Two calls at once both take a budget's last room | `tests/test_budgets_and_replays.py::test_two_calls_at_once_on_a_budget_with_room_for_one_serve_one` | Yes |
| A re-run pays again, or a replayed stream parses into another message | `test_the_same_request_under_one_replay_key_is_answered_once_streamed_or_not` | Yes |
| A changed request is answered from the old record | `test_a_changed_request_under_the_same_replay_key_reaches_the_provider` | Yes |
| A failed call keeps its reservation | `test_a_provider_failure_gives_its_reservation_back` | Yes |
| Another tenant's budget id reaches that budget | `test_another_tenants_budget_id_is_not_found_and_reserves_nothing` | Yes |
| The closing call is used to keep working | `test_a_second_closing_call_and_a_closing_call_with_tools_are_refused` | Yes |
| A response drifts from the documented model | every test, through the contract hook | Yes |

## Gotchas

| Topic | Detail |
|---|---|
| OpenAI clients retry a 429 twice by default | A caller must set `max_retries=0`, or one over-limit request is three calls and three denied rows |
| The OpenAI SDK is typed against httpx2 | An injected client is an `httpx2.AsyncClient`; httpx's runs but fails the type check |
| The check runs before the call | A key under its cap may make one call that takes it over; the next is refused. A reservation per call would close it |
| Concurrent calls race the key's cap | Two calls checked at once both pass the key's own caps; spend is added with one `UPDATE … SET spent = spent + cost`, so it is never lost, only overshot. A conversation or run budget (`X-Budget-Id`) reserves before the call and does not race |
| Prompt-free logging needs a real check | A test that looked for one late prompt fragment passed while a cut prompt was being logged; it now checks several fragments of prompt and reply |

## Not built yet

| Item | Where it goes |
|---|---|
| agents-service's KeyAdmission adapter (`/v1/models/admit` before a thread opens) and use cases uc-016, uc-017 | Next slice; turns already run through completions (uc-028) |
| Retries and timeouts, failover with evidence, redaction | Later slices, per the ADR's day-one table |
| A real call to Bedrock, Gemini and Anthropic, and Gemini's thinking budget field | The adapters follow the providers' published OpenAI-compatible APIs; none has been called with a real key |
| Azure OpenAI with Entra ID (managed identity) sign-in; a per-connection option to refuse an answer from another region; one call against a real resource | Later; the real call waits for a customer's resource |
| Data-plane gateway (Portkey) behind this service | Deployment |
| Budgets: cached tokens, the `models.budget_exhausted` event, the weekly budget sweep and the sweep that releases expired reservations | Next slices of the agents v2 gateway work (`docs/design/agents-v2/model-gateway.md`) |
