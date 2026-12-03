# Model provider proxy: design

Status: draft for review, 2026-12-03. Carries out the 2026-11-30 decision in [ADR-0008](ai-gateway.md). Nothing on this
page is built.

Review verdict, 2026-12-03: **changes**. Six blocking findings, each with file:line, in
[Review (fresh context)](#review-fresh-context); the tests to write first are in
[Acceptance criteria and tests](#acceptance-criteria-and-tests).

Every model call already passes through our own gateway, which checks the caller's key, the alias, the budget and the
data rules, then talks to the provider itself. This design puts a small open-source proxy between our gateway and the
providers. The proxy holds no data and no keys of its own: it translates each call into the provider's own API and
retries a call that failed fast. Our gateway keeps everything it decides today, so the console, the agents and the
budgets see no change.

## Scope

| In (phase 1) | Out | Later |
|---|---|---|
| The proxy as its own container, pinned by image digest and signature, in every shipped layout (compose, Kubernetes, Fly) and in one CI job | The proxy's database, its virtual keys, budgets, spend logs, admin UI and guardrails | Fallback to a second deployment or model (D3): phase 1 has an empty fallback list |
| models-service sends every non-scripted chat and embedding call to the proxy's OpenAI-compatible route | Moving budgets, replay or the call log out of models-service | Anthropic and Gemini through the proxy's native adapters instead of their OpenAI-compatible endpoints |
| Retries of fast failures in the proxy's committed config | Testing a key and listing an account's models (stay direct, D5) | Running the proxy on cloud boxes, which have no Docker (D1) |
| Supply-chain checks: digest pin, signature check, Dependabot, no `litellm` in `uv.lock` | Any change to who may do what | Mutual TLS between models-service and the proxy in customer installs |

## Traceability

| Item | How this serves it |
|---|---|
| Model-traffic mandate (problem statement) | models-service stays the one entry point for model traffic; the proxy is reachable only from it |
| ADR-0008 day-one table: "Retries and timeouts" | Moves from "later" (`docs/services/models-service/overview.md:189`) into the proxy's config |
| ADR-0008: "failover only to aliases that have evidence" | Phase 1 has no fallback (D3) |
| Platform rule "a service never holds a provider key" (`docs/architecture/platform-choices.md:35`) | Provider keys stay sealed in models-service and travel per request; the proxy never stores one |

## Today, reproduced (read from code on develop at `9e14ac01d`)

| Step | Where |
|---|---|
| Every agent, workflow, knowledge and document call reaches models-service on `POST /v1/models/chat/completions` or `/v1/models/embeddings` | `docs/architecture/service-map.md:22`, `deploy/fly/staging/apps.py:116` |
| The gate checks key, budget, alias kind, sensitivity and images, and fixes the price from the alias row | `services/models-service/src/ops_models/app.py:2040` to `:2062` |
| The provider key is read from the account's sealed store (or the shared scope) per call | `app.py:2070` to `:2082`, `services/models-service/src/ops_models/provider_keys.py` |
| An adapter is picked from the registry entry and talks to the provider over one `httpx` client with a 60 second timeout | `app.py:2085`, `providers.py:567` (`provider_for`), `providers.py:563` (`ADAPTERS`), `app.py:658`, `packages/ops_service_kit/src/ops_service_kit/settings.py:84` |
| Adapters: OpenAI-compatible (OpenAI, Anthropic and Gemini through their OpenAI-compatible endpoints, vLLM, Ollama), Azure OpenAI, Bedrock (SigV4, unverified against a real account), scripted | `providers.py:309`, `:432`, `:487`, `:199` |
| A provider failure is classified in one table (status and message per code); a 401 or 403 body is never read, since it can echo the key; Retry-After is passed on | `providers.py:80` to `:95`, `:332` to `:341` |
| Azure's `x-ms-region` header is recorded and a region other than the connection's is logged (warn only) | `providers.py:419` to `:476` |
| A stream reads its first chunk before answering 200, and writes one error row if it breaks later | `app.py:2180` to `:2215` |
| No retry and no fallback anywhere in models-service; the agent loop asks again | `docs/design/agents-v2/model-gateway.md` ("Must not own: retries and fallback order") |
| Testing a key and listing models go to the provider directly through `PublicFetch`, which refuses private addresses | `services/models-service/src/ops_models/key_check.py:1` to `:10` |
| Dev and the CI use cases reach the fake OpenAI at a loopback URL; staging binds its only connection to `http://127.0.0.1:8746/v1` on the same machine; unit tests and most use cases use the in-process scripted adapter | `scripts/stack.sh:205`, `deploy/fly/processes.toml` (`[process.fake]`), `.github/workflows/ci.yml:533` |
| Shipped layouts run with `OPS_ENVIRONMENT=production`: staging, the compose install and Kubernetes | `deploy/fly/fly.toml:26`, `deploy/compose/app.yaml:16`, `deploy/k8s/base/shared/settings.yaml:7` |

Where today's behaviour stops: models-service is both the policy gateway and the HTTP client of every provider. Adding
a provider API, retries or a second deployment means writing adapter code in models-service.

## Parts that already do this job

| Job | Owner today | After |
|---|---|---|
| Keys, aliases, budgets, replay, call log, sensitivity and image clearance | models-service (`app.py`, `store/`) | Unchanged, sole owner |
| Translating to each provider's API | `providers.py` adapters | The proxy. The `scripted` adapter stays; the three HTTP adapters stay only as the dev path of D1 |
| Classifying a provider failure | `providers.py:80` (`PROVIDER_FAILURES`) | Unchanged; the proxy's statuses are mapped into it |
| Retries | Nobody (the loop asks again) | The proxy, for fast failures only |
| Fallback | Nobody | Nobody in phase 1 (D3) |
| Model prices and context sizes | `catalog/models.json`, refreshed from LiteLLM's price table by `scripts/sync_catalog.py:25` | Unchanged. The proxy's own cost numbers are ignored (D7) |
| Key test and model list | `key_check.py` | Unchanged (D5) |
| Image pins and their updates | `deploy/fly/Dockerfile:18` to `:21` (digest-pinned bases), `.github/dependabot.yml` docker entry | One more pinned image, watched the same way |

## Domain model, API and UI

| Section | Change |
|---|---|
| Domain model | None. No table, column or migration |
| API | None on any public route. One internal setting pair (below) and no new error code: every proxy outcome maps to an existing `provider_*` code |
| UI mapping | None. Settings > Model providers works as today |

## How a call flows

```mermaid
sequenceDiagram
    participant C as Caller (agents, kb, documents)
    participant M as models-service
    participant P as Provider proxy (no database)
    participant X as Provider
    C->>M: POST /v1/models/chat/completions (model key, alias)
    M->>M: gate: key, budget reservation, alias, sensitivity, images, price
    alt alias on the scripted connection
        M->>M: ScriptedProvider answers in process
    else any other connection
        M->>P: POST /v1/chat/completions, master key, model "openai/<id>", api_key and api_base in body
        P->>X: provider API call (one retry on a fast failure)
        X-->>P: answer
        P-->>M: OpenAI-shaped answer and routing headers
        M->>M: refuse if the routing headers show a fallback
    end
    M->>M: settle spend, write call-log row
    M-->>C: answer under the alias name
```

## Changes per layer

| Layer | File | Change |
|---|---|---|
| Settings | `packages/ops_service_kit/src/ops_service_kit/settings.py` (beside `models_fake_openai_url`, `:446`) | `models_gateway_url: str \| None`, `models_gateway_key: SecretStr \| None` (env `OPS_MODELS_GATEWAY_URL`, `OPS_MODELS_GATEWAY_KEY`). No check here: a check in the shared settings would stop every service |
| Start-up | `services/models-service/src/ops_models/__main__.py` (beside `require_keys`) | Outside dev, models-service refuses to start without both settings, naming the variable; then calls the proxy's `GET /v1/models` with the master key and refuses to start on 401, so a wrong master key is a start-up error and a 401 at call time is always the provider's |
| Adapter | `services/models-service/src/ops_models/providers.py` | New `GatewayProvider(OpenAICompatibleProvider)`: posts to `{gateway}/v1/chat/completions` and `/v1/embeddings` with the master key as bearer, `model` as `<prefix>/<model id>`, and the connection's `api_key`, `api_base`, `api_version` (Azure) or AWS pair and region (Bedrock) in the body. Keeps `_answered` (`:332`): a 401 or 403 body is never read |
| Status mapping | `providers.py:110` (`answered`) | Maps the proxy's statuses into `PROVIDER_FAILURES`, including 408 as `provider_timeout` (**unverified** that the pinned proxy answers a provider timeout with 408). Retry-After is passed on when the proxy forwards it (**unverified**) |
| Azure region | `providers.py:469` (`_answered`) | Reads the region from the proxy's forwarded provider header (**unverified** name, believed `llm_provider-x-ms-region`); if absent, the region check reads nothing and the call log loses the warning. The check is warn-only today, so no call changes |
| Adapter choice | `providers.py:567` (`provider_for`), `:563` (`ADAPTERS`) | With a gateway URL set, every entry except `scripted` builds a `GatewayProvider`; without one (dev only) today's adapters run |
| Registry | `services/models-service/src/ops_models/registry.py:97` (`ProviderEntry`), `registry/providers/*.json` | New field `gateway_prefix` (`openai`, `azure`, `bedrock`); `scripted.json` has none. Phase 1 sends Anthropic and Gemini as `openai/` with their OpenAI-compatible base, so their behaviour does not change |
| Fallback guard | `app.py:2218` (complete) and `:2186` (stream, first chunk) | A response whose routing headers show a fallback was used (**unverified** header name, believed `x-litellm-attempted-fallbacks`) is refused with the existing `provider_error`, logged with the reason, and the reservation released. The response's `model` field is not compared: providers answer with a dated snapshot, and Azure with the base model instead of the deployment |
| Timeout | `app.py:658`, `settings.py:84` | `PROVIDER_WAIT_S` stays 60 and stays the outer deadline. The proxy's per-attempt timeout is 50 |
| Proxy image | new `deploy/model-gateway/Dockerfile` | One line `FROM ghcr.io/berriai/litellm-non_root:<tag>@sha256:<digest>` plus `COPY config.yaml`. The one place the pin lives; every layout builds from it |
| Proxy config | new `deploy/model-gateway/config.yaml` | Wildcard model groups per prefix, retry policy, timeouts, empty fallbacks; no secret. Shown below |
| Laptop compose | `deploy/compose/compose.yaml`, `scripts/stack.sh:205` | Service `model-gateway` under profile `gateway`, port bound to `127.0.0.1`, `extra_hosts: host.docker.internal:host-gateway`. `make up OPS_MODEL_GATEWAY=1` starts it, sets the two settings, starts the fake OpenAI on all addresses and seeds `openai-local` at `http://host.docker.internal:<port>/v1`, the address as the proxy sees it |
| Compose install and quick try | `deploy/compose/app.yaml` (`models` at `:138`), `deploy/compose/try.yaml` | `model-gateway` on the internal network, no published port; `models` gets the two settings. The fake in `try.yaml` is bound by its compose service name, which the proxy resolves |
| Kubernetes | `deploy/k8s/base/` (a Deployment and an internal Service), `deploy/k8s/overlays/kind/fake-model.yaml`, `deploy/release/install_proof.sh` | Same as compose; the kind overlay's fake is reached by its Service name; the install proof checks one call through the proxy |
| CI | `.github/workflows/ci.yml` | New job `model-gateway`, run when `services/models-service/**`, `deploy/model-gateway/**`, `deploy/compose/**` or `deploy/k8s/**` changes: `cosign verify` the base image, build, start proxy, fake OpenAI and models-service in compose, run the tests below and use case uc-028 at the api layer. The four use-case shards (`ci.yml:477`) are unchanged (D1) |
| Boxes | `scripts/box-setup.sh` | No change in phase 1: a box has no Docker (`docs/architecture/cloud-boxes.md:3`), so it runs the dev path (D1) |
| Fly staging | `deploy/fly/staging/apps.py` (table at `:159`), generated `deploy/fly/staging/model-gateway.toml`, `deploy/fly/processes.toml`, `deploy/fly/connect_model.py` | An internal-only app built from `deploy/model-gateway/Dockerfile`, no public service, reached at its `.internal` address (D2). The runtime machine's `models` process gets the two settings; `[process.fake]` listens on the private address (`FAKE_OPENAI_HOST = "::"`); the staging connection is rebound with `connect_model.py --base-url http://<runtime app>.internal:8746/v1`, the address as the proxy sees it |
| Supply chain | `.github/dependabot.yml`, new `scripts/check_model_gateway.py` with a self-test | Add `/deploy/model-gateway` to the docker entry's `directories`. The check fails on: no digest; a tag in 1.82.7 or 1.82.8; `litellm` in `uv.lock`; `allow_client_side_credentials: true`; any fallback entry; a timeout-class retry; a per-attempt timeout at or over `PROVIDER_WAIT_S` |
| Docs | `docs/services/models-service/overview.md`, `docs/architecture/service-map.md:22`, `docs/architecture/platform-choices.md:17`, `docs/deploy/fly-staging.md` | The proxy, its settings and how to run it |

A connection's stored base URL is now resolved by the proxy, not by models-service. Hosted providers are unaffected. A
self-hosted model on a private address must be reachable from the proxy; key tests from models-service still refuse
private addresses, as today.

## Proxy config (phase 1)

```yaml
# deploy/model-gateway/config.yaml: no secrets. Provider keys arrive in each request from models-service.
model_list:
  - model_name: "openai/*"
    litellm_params: { model: "openai/*", configurable_clientside_auth_params: ["api_base"] }
  - model_name: "azure/*"
    litellm_params: { model: "azure/*", configurable_clientside_auth_params: ["api_base", "api_version"] }  # api_version: unverified
  - model_name: "bedrock/*"
    litellm_params: { model: "bedrock/*" }   # AWS pair per request: unverified, spike first (open question 3)
router_settings:
  num_retries: 1
  timeout: 50            # per attempt; models-service waits 60
  stream_timeout: 50
  retry_policy:
    TimeoutErrorRetries: 0
    RateLimitErrorRetries: 1
    InternalServerErrorRetries: 0
    BadRequestErrorRetries: 0
    AuthenticationErrorRetries: 0
    ContentPolicyViolationErrorRetries: 0
  fallbacks: []          # empty in phase 1 (D3); the check script refuses any entry
litellm_settings:
  turn_off_message_logging: true
  callbacks: []
  drop_params: false
general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
```

The setting names follow the proxy's documentation, which describes later releases than the 1.108 line; each is
checked against the pinned release when the CI job first loads the config (open question 2). A connection error to
the provider is retried once by `num_retries`; a 5xx is not, because a slow 5xx followed by a second attempt could
pass models-service's 60 seconds.

## How keys reach the proxy without a file

| Secret | Held by | Reaches the proxy as | Never |
|---|---|---|---|
| Provider keys (per account, and the install's shared default) | models-service's sealed store (`provider_keys.py`, `OPS_SECRETS_KEY`) | `api_key` (or the AWS pair) in the body of each request, over loopback (laptop compose), the compose or cluster network, or Fly's private network (WireGuard) | In `config.yaml`, in the proxy's environment, in an image, on disk |
| Proxy master key | The deploy's secret store: Fly secret `LITELLM_MASTER_KEY` on the proxy app and `OPS_MODELS_GATEWAY_KEY` on the runtime app; a compose or Kubernetes secret for installs; the laptop's secret manager for a laptop stack; a random value per CI run | Environment variable read by `os.environ/` | In a committed file or a log line |

The proxy's documentation says a request-body `api_key` replaces the configured key for that request only, and an
`api_base` is accepted only on a deployment that lists it in `configurable_clientside_auth_params`
([clientside auth][clientside]). The proxy-wide switch `allow_client_side_credentials` stays off, and the check script
refuses it. The `api_base` a request names is the connection's base URL, which an account admin already sets today. The
proxy needs outbound access to the provider hosts; models-service keeps its own outbound access for key tests (D5).

## Retries and fallbacks

| Rule | Why |
|---|---|
| Retry once on a rate limit or a connection error, never on a timeout, a 5xx or a refusal | Those two fail fast and the provider bills nothing for them; a timed-out or slow failed attempt may still be billed, and a second one could finish after models-service has given up |
| Per-attempt timeout 50 s inside models-service's 60 s | A slow attempt ends at 50 s and models-service answers `provider_timeout` |
| A stream is never retried after its first chunk reached models-service | models-service has already answered 200 (`app.py:2183` to `:2188`); a second attempt would send a second answer. **Unverified** that the proxy holds to this; test 8 proves it |
| No fallback in phase 1 | A request's `api_key` and `api_base` override every deployment's, so a second deployment of the same model gets the same endpoint and key: a fallback would only repeat the call. A real fallback needs its own key, which is D3 |
| The loop's own "ask again" stays | `docs/design/agents-v2/model-gateway.md` keeps retries out of models-service; the proxy's retry sits below one ask, so one ask is still one reservation and one settle |

This narrows the existing design's "must not own retries and fallback order" to models-service only: the proxy owns
the transport retry of a single ask, which models-service does not see.

Residual: a rate-limited attempt retried after a long Retry-After can still pass 60 seconds; models-service then
answers `provider_timeout` and releases the reservation, and a second attempt that succeeds is billed by the provider
without a call-log row. The rows exist only for answers models-service saw.

## The scripted model

| Where | Double | Reaches the proxy |
|---|---|---|
| Unit tests, service tests, most use cases, the agents kernel tests | `ScriptedProvider` in process (`providers.py:199`), alias on the `scripted` connection | No. `provider_for` never builds a gateway provider for it, so these tests need no container |
| CI job `model-gateway`, staging, a laptop with `OPS_MODEL_GATEWAY=1`, compose and Kubernetes proofs | `fake_openai` (`services/models-service/scripts/fake_openai/app.py`) as an OpenAI-compatible connection behind the proxy | Yes: models-service, then the proxy, then the fake, the same route a real provider takes |
| Boxes and the CI use-case shards | `fake_openai` through today's direct adapter (dev path, D1) | No |

## Decisions

| # | Question | Options | Recommendation |
|---|---|---|---|
| D1 (owner) | Where the proxy is required | A. Required outside dev (staging and every install); dev uses it when `OPS_MODELS_GATEWAY_URL` is set, else today's adapters. B. Required everywhere, dev included, which needs a non-Docker way to run it on boxes (a hash-pinned PyPI install in its own venv, the channel that was backdoored) | **A.** Boxes have no Docker, and B brings the PyPI channel back. Cost: the three HTTP adapters stay as a dev-only second path until boxes can run the image, and real-model checks on boxes do not pass through the proxy |
| D2 (owner) | How the proxy runs on Fly staging | A. Its own internal-only Fly app (a new app needs an owner yes). B. A sidecar container in the runtime machine (Fly's multi-container machines, **unverified** for our deploy). C. Copy the proxy's files into the runtime image (its base image differs from ours, so its Python would not run) | **A.** Same shape as the existing per-image `fake` app (`deploy/fly/staging/fake.toml`); 256 MB, no public port |
| D3 (owner) | How a fallback becomes real | A. Phase 1 has none; later, models-service sends a second connection's key with the request (**unverified** that the proxy accepts per-request fallback credentials). B. Install-wide fallback keys in the proxy's environment, a second owner of keys. C. Fallbacks only for the install's shared default model | **A.** Keeps keys in one place; ADR-0008 also asks for evidence per alias before failing over to another model |
| D4 | Which proxy release line | The LTS line (1.108.x, image `litellm-non_root`, signed keylessly by the project's release workflow) or the latest line (1.112.x) | **LTS, non-root image**, pinned by digest. The 30-day cooldown against frequent LTS patches is open question 5 |
| D5 | Key test and model list | Through the proxy, or stay direct | **Direct.** They are not completions, the proxy has no generic "list this account's models", and `key_check.py` already limits where a key may go |
| D6 | Provider keys to the proxy | Per request from models-service, or in the proxy's environment | **Per request.** Keys are per account and sealed; an environment key would be a second owner |
| D7 | The proxy's cost numbers | Use them, or keep models-service's prices | **Keep ours.** Prices are per alias version and already on every row |

## Security, audit and evidence

| Topic | Rule |
|---|---|
| Who may | No new "who may". The proxy is reachable only by models-service with the master key; no person or other service calls it, and no `ops_access` cell is added. Every existing cell (`settings.manage` for connections, keys and aliases) is unchanged |
| Logged | models-service's call-log row is unchanged and stays metadata only. The proxy runs with message logging off and no callbacks, so it writes no prompt, completion or key |
| Evidence | An alias version's evidence names the model it was tested on; with no fallback, that model is the one that answers |
| Network | Proxy port: loopback on a laptop, the internal network in compose and Kubernetes, no `[[services]]` on Fly. Outbound: the provider hosts |

## Non-functional

| Item | Target |
|---|---|
| Added latency | Under 20 ms at the median per call on the same machine or private network (measured in the CI job, reported, not gated) |
| Memory | 256 MB Fly machine; raise only on a measured out-of-memory |
| Availability | Proxy down is a 502 `provider_unreachable` per call, as an unreachable provider is today; Fly restarts the machine |

## Failure modes and one test each

| # | Failure mode | Layer | Test | Revert to see it fail |
|---|---|---|---|---|
| 1 | A provider key appears in the proxy's output | CI job | Send a call with a canary key through the proxy to the fake; scan the proxy's stdout and stderr for the canary | Set `turn_off_message_logging: false` and log level debug |
| 2 | A provider's 401 body (which can echo the key) reaches the caller or our log | api | Fake answers 401 with the canary in its body; the response and the models-service log hold no canary, code `provider_auth_failed` | Read the body in `_answered` |
| 3 | A key goes to another provider's host, or callers set any credential proxy-wide | static check | `check_model_gateway.py` refuses any fallback entry and `allow_client_side_credentials: true` | Add `{"openai/*": ["azure/*"]}` to `fallbacks` |
| 4 | Proxy down | api | Gateway URL on a closed port: 502 `provider_unreachable`, one error row, the budget reservation released | Let the connect error escape as a 500 |
| 5 | An answer from a fallback deployment is accepted as the alias's model | api | Fake behind the proxy sends the fallback routing header: `provider_error`, row records the reason, reservation released | Remove the fallback guard |
| 6 | Proxy open to callers without the master key, or models-service started with a wrong one | CI job | A call without the key, or with a wrong one, gets 401; models-service with a wrong key refuses to start | Unset `master_key` |
| 7 | Retries outlast models-service's wait, so a paid answer is never settled | static check | Per-attempt timeout under `PROVIDER_WAIT_S`, and zero retries for timeouts and 5xx | Set `TimeoutErrorRetries: 1` |
| 8 | A stream is retried after its first chunk, sending two answers | CI job | Fake breaks a stream after one chunk: the caller gets one error event and one error row, and the fake sees one request | Set `InternalServerErrorRetries: 1` with the stream breaking on a 5xx |
| 9 | Supply chain: an unpinned, unsigned or backdoored image, or `litellm` added to a Python project | static check plus CI job | `check_model_gateway.py` refuses a missing digest, tags 1.82.7 or 1.82.8, and `litellm` in `uv.lock`; the CI job runs `cosign verify` before building | Drop the digest from the Dockerfile |
| 10 | The scripted model starts needing the proxy | api | With the gateway URL on a closed port, a call on a scripted alias still answers | Build a gateway provider for `scripted` |
| 11 | An install outside dev starts with no proxy and talks to providers directly | unit | models-service start-up with `OPS_ENVIRONMENT=production` and no gateway URL exits, naming `OPS_MODELS_GATEWAY_URL` | Remove the check |

Eleven tests for a large change (budget 15). Tests 1, 6 and 8 need the container and run only in the `model-gateway`
CI job; 3, 7 and 9 are one script with its self-test; 2, 4, 5 and 10 go through models-service's public route, with a
real proxy in the CI job.

## Acceptance tests

| Check | Proof |
|---|---|
| A staging chat turn goes from models-service through the proxy to the fake | `make stg-smoke` passes, and the proxy app's log shows the request count rising with no prompt text |
| The CI job answers a chat on the fake alias through the proxy | uc-028 at the api layer inside the `model-gateway` job |
| The CI job is red when the pin, the config or a test above is broken | Each "revert" in the table, once, with the red line in the PR |

## Open questions

1. D1, D2 and D3 above need an owner answer; D2's "A" creates a Fly app.
2. Each setting name in the config (retry policy keys, `stream_timeout`, the opt-in for `api_version`) and each response header named above is checked against the pinned 1.108 release when the CI job first loads it; any that differ are renamed there.
3. Bedrock through the proxy with the AWS pair per request is **unverified**: the clientside opt-in list documents `api_base`, `base_url` and `model_id`. If a spike shows the pair cannot travel per request, Bedrock stays on the direct adapter and is listed as a gap.
4. No real provider call goes through the proxy in phase 1: CI and staging use the fake, and boxes take the dev path. The first real call needs a laptop stack with `OPS_MODEL_GATEWAY=1` and a capped real key (at most 10 calls, with a prior yes), or a staging connection to a real provider.
5. The repo locks versions at least 30 days old (`.github/dependabot.yml`), and 1.108.0 (2026-11-04) is the only LTS patch that qualifies on 2026-12-04, against 23 later patches. Either pin 1.108.0 and let Dependabot raise it after the cooldown (security updates skip it), or allow the newest LTS patch as an exception for this image.

## Review (fresh context)

Reviewed 2026-12-03 by a session that did not write the design, against models-service on develop at `9e14ac01d`
(`services/models-service/src/ops_models/`, cited below as `providers.py`, `app.py`, `__main__.py`) and against the
proxy's own source at tag `v1.108.0`, cited as `litellm:<path>:<line>`. Page lines are cited as `:N`. Where a fact was
read at one tag only, the row says so: no tag or digest is pinned on this page yet.

**Verdict: changes.** The shape is right: its own container, no database, keys per request, the scripted model
untouched. Six gaps would let a build pass its tests and still break a call, a bill or a start-up.

### Blocking

| # | Finding | Where | Rule | Change |
|---|---|---|---|---|
| B1 | Start-up does not say what happens when the proxy cannot be reached. Refusing to start makes the proxy a start-up dependency of every models-service route, the scripted model and key management included, which contradicts "proxy down is a 502 per call" and test 10. Starting anyway makes "a 401 at call time is always the provider's" false after a master-key change on one side | `:99`, `:223`, `:238`; `__main__.py:51` to `:69` | `CF3`, `OB4`; the 2026-11-30 decision (the proxy is never a dependency of models-service) | Decide it on the page (owner decision 2). Recommended: a wrong key (401) stops start-up; an unreachable proxy logs a warning and starts. A 401 that carries the proxy's own error type is answered `provider_unreachable`, never `provider_auth_failed` |
| B2 | The status mapping has no row for a provider the proxy could not reach. Today a closed port is 502 `provider_unreachable` with the admin's next step (`providers.py:133` to `:136`), and uc-060 step 5 asserts that code. Through the proxy the same fault comes back as an HTTP answer, which `answered` reads as `provider_error` ("retry in a moment"). "API: none" is not true until this is mapped | `:68`, `:101`; `providers.py:110` to `:116`; `docs/usecases/models-service/scripts/test-uc-060-api.py:121` | `OB3`, `TS5` | Add the mapping from the proxy's error type (read from the body, never on 401 or 403) to `provider_unreachable` and `provider_timeout`, and run uc-060 through the proxy (test 7) |
| B3 | After this change, staging and every install run the proxy's translation for Azure OpenAI and Bedrock, and no test anywhere exercises it: CI and staging put only the OpenAI-shaped fake behind the proxy, the four use-case shards and the boxes take the direct adapters, and the existing unit tests keep testing adapters that only dev runs. Bedrock's per-request key pair is still an open question, with a fallback ("stays on the direct adapter") that contradicts failure mode 11 | `:55`, `:103`, `:112`, `:132`, `:194`, `:257`, `:258`; `providers.py:432`, `:487`; `.github/workflows/ci.yml:477` to `:488` (the shards are warn-only) | `TS1`, `TS6`, `SC1` | One parity test in the `model-gateway` job (test 4): the same fixtures through the direct adapter and through the proxy, OpenAI and Azure shapes, compared at the fake's `/received` and in the call log. The fake already serves Azure's two paths (`services/models-service/scripts/fake_openai/app.py:471`, `:481`). Settle Bedrock by a spike before approval: either it is in test 4, or it is out of phase 1 and named in failure mode 11 as the one direct connection type |
| B4 | No failure mode covers token counts lost or reshaped by the proxy. Spend is settled from `usage` on the answer and on the last stream chunk (`providers.py:300` to `:302`, `:388`, `:403` to `:405`). A proxy that drops `stream_options`, renames a field or omits the usage chunk settles the call at zero, and every budget on it passes | `:227` to `:239`; `app.py:2207`, `:2222` | `SC1` (every call metered), `TS1` | Test 4 asserts the call-log row's tokens and cost equal the direct path's, stream and non-stream |
| B5 | The `model-gateway` job is not added to the `needs` of `ready` and `ci-ok`, so a red run does not hold the merge queue, and a Dependabot bump of the image could merge unverified. Its path filter also omits `packages/ops_service_kit/**`, where both new settings and `PROVIDER_WAIT_S` live | `:112`; `.github/workflows/ci.yml:643`, `:680`; `packages/ops_service_kit/src/ops_service_kit/settings.py:84` | `DL2`, `DL9`, `SC4` | Add the job to both `needs` lists, planned by the `plan` job like the others, and add the kit path |
| B6 | The page accepts that a rate-limited attempt retried after a long Retry-After can finish after models-service gave up: the provider bills it and no row records it. That is failure mode 7 left open, and models-service already passes a 429 and its Retry-After to the caller, who waits and asks again (`providers.py:341`; `services/models-service/tests/test_provider_failures.py:127` to `:129`) | `:139`, `:175`, `:184` to `:186`, `:235` | `SC1`, `OB6` | Owner decision 3. Recommended: `RateLimitErrorRetries: 0` in phase 1, so the proxy retries a connection error only; the check script refuses any other retry class |

### Should

| # | Finding | Where | Rule | Change |
|---|---|---|---|---|
| S1 | The per-request claim cites documentation for later releases. Read from source at `v1.108.0`: `api_base` and `base_url` are refused unless the deployment opts in (`litellm:litellm/proxy/auth/auth_utils.py:465` to `:516`); the opt-in is found for a wildcard route (`litellm:litellm/router.py:11716` to `:11721`); `api_key`, `api_version` and the static AWS pair are not on the refused list (`auth_utils.py`, `_BANNED_REQUEST_BODY_PARAMS`); a request with `api_key` or `api_base` gets its own deployment that is never added to the shared list (`litellm:litellm/router.py:4313` to `:4326`), and when it names `api_base` the config's other credential fields are cleared and only the request's are written back (`litellm:litellm/router_utils/clientside_credential_handler.py:93` to `:140`). The fallback header exists under the believed name (`litellm:litellm/proxy/common_request_processing.py:1512`). Not established at this tag: 408 for a provider timeout, Retry-After passed on, the forwarded region header, and whether a private or loopback `api_base` is refused (`user_url_validation` defaults to true, `litellm:litellm/__init__.py:333`; no call site was found on the chat path). Between 1.108.0 and 1.108.23 the refused list grew by the Azure Entra credential fields, so these lines move inside the LTS line | `:153`, `:165` to `:167`, `:256` | agent-rules "only claims the repository can back" | Replace the docs citation with these source lines at the tag that is pinned, and keep the four unknowns as the first assertions of the CI job. Every test double sits on a loopback, compose or private address, so the address question decides whether the job can run at all |
| S2 | Test 5 cannot be produced through a real proxy: the proxy sets the fallback header, a provider cannot | `:233`, `:242` | `TS3` | Say it runs against a stub proxy injected as `upstream` (`app.py:645`, `:658`) |
| S3 | Test 1 scans the proxy's output after a successful call only. A proxy logs most on a failure | `:229` | `TS1` | Scan after a 401, a 500 and a broken stream as well, in the same test |
| S4 | The tag check for 1.82.7 and 1.82.8 cannot fail usefully: with a digest present the tag is not what is pulled | `:115`, `:237` | `DL9` | Verify the signature against the release workflow's identity and issuer (images are signed from 1.83.0, so an older one fails), and assert the running proxy reports the version the tag names |
| S5 | `GatewayProvider` extends the OpenAI-compatible adapter, so Azure's annotation filter is not carried over, and the region warning is lost if the header is absent | `:100`, `:102`; `providers.py:469` to `:484` | `LY7` | Say which Azure behaviours are kept, and cover them in test 4 |
| S6 | On Kubernetes the provider key crosses the pod network in clear text on every call; today it leaves models-service only inside TLS. Mutual TLS is "Later" | `:19`, `:162`, `:215` | `SC3` | Run the proxy as a second container in the models pod (loopback), which is still its own container, or add a NetworkPolicy and say so (owner decision 5) |
| S7 | The proxy is a new shipped dependency with no licence and network-behaviour entry planned | `:116` | `SC4` | Add `docs/architecture/dependencies.md` to the Docs row |
| S8 | No test shows one account's key never serves another account's call. The proxy fixed exactly that fault in its own history (`litellm:litellm/router.py:4318` to `:4324`) | `:227` to `:239` | `TN2`, `SC3` | Test 3 |
| S9 | "holds no data" is close but not exact: the router keeps failure counts in memory. Wildcard routes are exempt from cooldown at `v1.108.0` (`litellm:litellm/router.py:10376` to `:10381`, `litellm:litellm/router_utils/cooldown_handlers.py:393` to `:395`), so one account's failures do not block another's | `:8` | none | Reword, and let test 3 hold the exemption |
| S10 | "which an account admin already sets today" names a role where the cell is meant | `:168` | `AC1` | "which a holder of `settings.manage` already sets" |
| S11 | `provider_for` is at `providers.py:571`, not `:567` | `:37`, `:103` | none | Fix the reference |
| S12 | [ADR-0008](ai-gateway.md) line 25 gives "a new provider is a config entry" as a reason. Phase 1 sends Anthropic and Gemini through their OpenAI-compatible endpoints and leaves Bedrock unverified, so phase 1 delivers one retry of a connection error and the place for later translation | `ai-gateway.md:25`; `:17`, `:104` | none | Say on the ADR that wider coverage is a later phase |

Findings no written rule covers: S4 (a pin check that cannot fail), S9, S11, S12, and the cooldown question below.

### Decisions

| # | Review | Reason |
|---|---|---|
| D1 | Agree with A, with a change | CI is not a box: its runners have Docker. The direct adapters may stay as the dev path only if test 4 holds them equal to the proxy path in a required job |
| D2 | Agree with A | Same shape as `deploy/fly/staging/fake.toml`: no `[[services]]`, so the machine is not stopped when idle and answers on its private address |
| D3 | Agree with A | A second owner of keys is the thing this design avoids |
| D4 | Agree with the LTS non-root image; the patch is owner decision 1 | See "Version cooldown" |
| D5 | Agree | `key_check.py` already limits where a key may go |
| D6 | Agree | Backed by source at `v1.108.0` (S1); S6 covers the new hop |
| D7 | Agree | Test 4 asserts our numbers survive |

"Who may": no sentence on this page sets a rule by role name. The one rule (`:212`) names `settings.manage` and adds
no cell, which matches `app.py:762`, `:771`, `:1046`. S10 is wording.

### Version cooldown

| Fact | Source |
|---|---|
| The repository holds every version update back 30 days, docker included | `.github/dependabot.yml:1` to `:4`, `:40` to `:44` |
| "Security updates skip it" (`:259`) is not known to hold for images: Dependabot's security updates follow advisories for package ecosystems, and no check on this page watches the proxy's own advisories | **Unverified** for the docker ecosystem; confirm before relying on it |
| The LTS line ships a patch most days (1.108.4 on 2026-11-09 to 1.108.23 on 2026-12-02) and at least one tightens credential handling | release list; S1 |
| The March 2026 compromise came through the project's own release pipeline. A signature made by that pipeline would have verified. The cooldown is the control that covers that case; the bad releases were withdrawn within hours | [ADR-0008](ai-gateway.md) sources |

Recommendation (owner decision 1): keep the 30-day rule as the default for this image and pin the newest LTS patch that
is 30 days old. Allow one written exception: a patch whose notes name a security fix that applies to how we run the
proxy may be taken after 7 days by a person's pull request that links the note, with the signature check green. The
proxy is reachable only by models-service with the master key, which removes most of the proxy's admin and key-management
surface from our exposure.

### Decisions the owner must make

| # | Decision | Recommendation |
|---|---|---|
| 0 | Container (A) or the package inside models-service (B) | A, because of what a bad release could read; see "Second option" for what would change it |
| 1 | Which LTS patch, given the 30-day rule | The newest patch 30 days old; a 7-day exception for a named security fix |
| 2 | Does models-service start when the proxy cannot be reached | Yes, with a warning; only a wrong master key stops it (B1) |
| 3 | Does the proxy retry a rate limit | No in phase 1; a connection error only (B6) |
| 4 | D1, D2 and D3 | A, A and A, with test 4 as the condition on D1 |
| 5 | Kubernetes: a second container in the models pod, or its own Deployment | The second container, so the key stays on loopback (S6) |

### Second option: the package inside models-service

Asked 2026-12-03: weigh the same library as a Python package imported by models-service, with no container. Option A
is this page; option B is the package. Facts for B were read from the package's source at `v1.108.0` and from a
resolve of `litellm==1.108.0` on Python 3.12 against this repository's `uv.lock`. Nothing was installed or run: memory,
import time and installed size are **not measured** here and wait for the prototype's numbers. Deploying to separate
machines through platform-service is out of scope.

| Question | A: proxy in its own container | B: package inside models-service |
|---|---|---|
| What it pulls into models-service | Nothing. Two settings and one adapter | 60 packages resolved; 39 are already in `uv.lock`, 21 are new to the workspace (`litellm`, `aiohttp` and its six helpers, `tokenizers`, `tiktoken`, `huggingface-hub`, `hf-xet`, `fsspec`, `tqdm`, `filelock`, `fastuuid`, `h2` and its two helpers, `importlib-metadata`, `zipp`). `boto3` moves from 1.43.103 to at least 1.43.117 for every project in the workspace, since the lock is shared. Installed size and memory: **not measured**; the staging models machine has 256 MB (`deploy/fly/staging/apps.py:159`) |
| Supply-chain channel | The signed image, by digest. The March 2026 backdoor was not in the images | PyPI, the channel that was backdoored. `uv.lock` records a sha256 per file and a locked sync refuses any other file, so a swapped file fails; a bad release that is itself locked does not |
| Pin and cooldown | Digest in one Dockerfile; signature checked in CI; a 30-day hold, with no advisory feed for images (see "Version cooldown") | A version in `uv.lock` with hashes; the lock's cutoff is 2026-09-27 (`pyproject.toml:42`), so 1.108.0 (2026-11-04) needs a named `exclude-newer-package` exception, or an older release is chosen. The 30-day hold would have kept 1.82.7 and 1.82.8 out: they were withdrawn within hours. Advisories for Python packages reach Dependabot and `scripts/deps_audit.py` (`SC4`), which images do not get |
| What a bad release could read | Keys in the calls that pass through it. No database, no sealing key | Everything the models-service process holds: `OPS_SECRETS_KEY`, so every account's stored provider key, and the database connection (`__main__.py:57` to `:60`). The process also has open outbound access by design |
| Other surface | One process we do not import; its 59 dependencies stay in its image | 21 more packages inside the gateway process, each a channel of its own. The package reads its price table from the network at import unless `LITELLM_LOCAL_MODEL_COST_MAP=True` (`litellm:litellm/litellm_core_utils/get_model_cost_map.py:392`), which an install with no outside access and `SC6` both need set |
| Retries | In the proxy's config; models-service cannot see an attempt (B6) | In process, as an argument per call, with the attempt count visible to models-service, so a retried call can be settled and logged as one ask. The same router class the proxy runs |
| Fallbacks | A per-request key overrides every deployment, so a fallback needs D3 | A fallback entry is a mapping that can carry its own key (`litellm:litellm/main.py:661` to `:663`), read from the sealed store at call time. D3 is no longer a question. Still gated by "evidence per alias" in ADR-0008 |
| Keys | In the body of a call over a network hop, guarded by a master key; clear text on a Kubernetes pod network (S6) | Passed as function arguments. No hop, no master key, no second secret to rotate |
| Failures | HTTP statuses mapped back to our codes, with four behaviours unverified (B2, S1) | Typed exceptions mapped once to `PROVIDER_FAILURES`; no proxy-down case, no start-up probe (B1 and B2 do not arise) |
| Scripted model | Untouched; `provider_for` never builds a gateway provider for it | Untouched in the same way: one new adapter beside `ScriptedProvider` in `ADAPTERS` (`providers.py:563`). The package is imported by models-service's tests whether or not they call it |
| One path or two | Two: boxes and the CI shards stay on the direct adapters (D1, B3) | One: a box needs no Docker to import a package, so dev, CI, staging and installs run the same code |
| Deploy cost | One more image, a Fly app (256 MB), a compose service, a Kubernetes container, a master key in each layout, a CI job that pulls and verifies the image | None in any layout. A larger models image and, if the prototype shows it, a larger models machine |
| The 2026-11-30 decision | Carries it out | Reverses its second row ("never a Python dependency of models-service or any other project") |

**Recommendation: A, the container, with the changes in this review.** The deciding fact is the row "what a bad
release could read". models-service holds the key that unseals every account's provider keys, and a database
connection. B puts a package with a recent compromise on its own release channel, and 20 more packages, inside that
process; A lets the same code see only the keys of calls in flight, with no store behind it. B's hash pin and 30-day
hold are real controls and would have stopped the March release, but they do not shrink what a later bad release
reaches. Every other row favours B: one path, no hop, no master key, fallbacks that work, no deploy cost, and four of
this review's six blocking findings (B1, B2, B3's two paths, B6's unseen retry) do not arise.

What would change the recommendation: if a customer's security review accepts the package inside the gateway process,
or if phase 2 (native Anthropic, Gemini and Bedrock translation, fallbacks) is wanted soon, B is the smaller design and
the choice is owner decision 0. A third reading is cheaper than both for phase 1 alone: phase 1 delivers one retry of a
connection error, which the existing adapter could do in a few lines, leaving the library choice until translation is
needed. The prototype's memory and size numbers decide only whether B fits the 256 MB machine; they do not change the
row the recommendation rests on.

### Check output

`make pm-design-check P=docs/architecture/decisions/ai-gateway-litellm-proxy.md`:

```text
ai-gateway-litellm-proxy.md: 0 finding(s); no mock folder, (b) skipped
design-page-check: ok, 0 finding(s) on 1 page(s)
```

## Acceptance criteria and tests

Supersedes the table in "Failure modes and one test each" where the two differ. Tests are written and seen red before
any product code (`TS3`, `TS7`). Layer `api` means through models-service's public route; "check" is a gate script
with a self-test (`DL9`), which is not a use-case layer.

### Failure modes

| # | Failure mode | Covers |
|---|---|---|
| F1 | A provider key appears in the proxy's output, on a success or a failure | key leakage |
| F2 | A provider's 401 or 403 body, which can echo the key, reaches the caller or our log | key leakage |
| F3 | A call goes out with another account's key, or to another connection's host | key leakage, tenancy |
| F4 | The proxy changes the request the provider gets, or the token counts we settle on | wrong model routed, billing |
| F5 | The proxy is down and a call fails as a 500, leaks a reservation or writes no row | proxy down |
| F6 | The proxy is down and the scripted model, the admin routes or start-up stop working | proxy down |
| F7 | A provider that cannot be reached, times out or rate-limits is reported under the wrong code, or loses Retry-After | proxy down, contract |
| F8 | An answer from a fallback is accepted as the alias's model | wrong model routed |
| F9 | The proxy answers a caller without the master key, or a 401 from the proxy itself is reported as the account's key | key leakage |
| F10 | A retry outlasts models-service's wait, so a billed answer is never settled | billing |
| F11 | A stream is retried after its first chunk | wrong answer |
| F12 | The image is unpinned, unsigned or older than 1.83.0, or `litellm` enters a Python lock file | supply chain |
| F13 | The config gains a cache, a callback, a fallback, a database or proxy-wide client credentials | key leakage, wrong model routed |
| F14 | An install outside dev starts with no proxy and calls providers directly | policy |

### Tests

Fourteen tests for a large change (budget 15). New use cases take the next free ids in `docs/usecases/README.md`.

| # | Mode | Layer | Use case | Given / When / Then | Revert to see it fail |
|---|---|---|---|---|---|
| 1 | F1 | api, `model-gateway` job | new | Given the proxy and the fake, and a canary key on the connection. When one call succeeds, one gets 401, one gets 500 and one stream breaks. Then the proxy's stdout and stderr hold no canary | Set message logging on and the log level to debug |
| 2 | F2 | api | none (`tests/test_provider_failures.py`) | Given a stub proxy that answers 401 with the canary in its body. When a completion is sent. Then 502 `provider_auth_failed`, and neither the answer nor the log holds the canary | Read the body in `_answered` |
| 3 | F3 | api, `model-gateway` job | new | Given two accounts, each with its own key and its own base URL on the fake, and a model id that contains a slash. When account A gets five 401s and then both accounts call in turn. Then every request in `/received` carries its own account's key, arrived at its own base, and names the model id without the prefix; B's calls all answer | Build the gateway provider once per process instead of per call |
| 4 | F4 | api, `model-gateway` job | uc-060, extended | Given the same fixtures (chat, stream, tools, embedding; OpenAI and Azure connections). When each runs through the direct adapter and through the proxy. Then the bodies in `/received` match apart from a listed set of fields, and the call-log rows match on tokens, cost and model. This is the end-to-end path through the real services | Set Azure's `gateway_prefix` to `openai`, or drop `stream_options` in `GatewayProvider.stream` |
| 5 | F5 | api | none (`tests/test_provider_failures.py`) | Given the gateway URL on a closed port. When a completion is sent. Then 502 `provider_unreachable`, one error row, the reservation released | Let the connect error escape |
| 6 | F6 | api | new | Given the gateway URL on a closed port. When models-service starts, a scripted alias is called and a connection is listed. Then it starts (owner decision 2), the scripted call answers and the list answers | Build a gateway provider for `scripted`; make start-up exit on a connect error |
| 7 | F7 | api, `model-gateway` job | uc-060 step 5 | Given the proxy, and the connection rebound to a closed port, then to a fake that sleeps, then to one that answers 429 with Retry-After 20. When each is called. Then `provider_unreachable`, `provider_timeout`, and `provider_rate_limited` with Retry-After 20 | Remove the proxy error-type mapping |
| 8 | F8 | api | none | Given a stub proxy that sets the fallback header. When a completion and a stream are sent. Then `provider_error`, the row records the reason, the reservation is released | Remove the fallback guard |
| 9 | F9 | api, `model-gateway` job | new | Given the proxy. When it is called with no key and with a wrong key, when models-service starts with a wrong key, and when the proxy's key changes under a running models-service. Then 401 twice, a start-up exit naming `OPS_MODELS_GATEWAY_KEY`, and `provider_unreachable` for the call, never `provider_auth_failed` | Unset `master_key`; drop the start-up probe |
| 10 | F10 | api, `model-gateway` job | new | Given a fake that answers 429 with Retry-After 30 once, then 200. When a completion is sent. Then the caller gets 429 inside 5 seconds and the fake saw one request (owner decision 3) | Set `RateLimitErrorRetries: 1` |
| 11 | F11 | api, `model-gateway` job | new | Given a fake that breaks a stream after one chunk. When a stream is read. Then one error event, one error row, and the fake saw one request | Set `InternalServerErrorRetries: 1` |
| 12 | F12 | check, plus the job | none | Given the Dockerfile and the lock files. When `check_model_gateway.py` and `cosign verify` run. Then they refuse a missing digest, a signature not from the release workflow's identity, a running version that differs from the tag or is under 1.83.0, and `litellm` in any lock file | Drop the digest; change the tag only |
| 13 | F13 | check | none | Given `config.yaml`. When the check runs. Then it refuses any key outside a listed set, and by name: a cache, a callback, a fallback, a database URL, `allow_client_side_credentials`, a retry class other than the decided one, and a per-attempt timeout at or over `PROVIDER_WAIT_S` | Add `cache: true` |
| 14 | F14 | api | none | Given `OPS_ENVIRONMENT=production` and no gateway URL. When models-service starts. Then it exits, naming `OPS_MODELS_GATEWAY_URL` | Remove the check |

### Acceptance criteria

| # | Criterion | Proof |
|---|---|---|
| 1 | Every test above was seen red for the stated reason before the code that turns it green | The red line per test in the pull request |
| 2 | The `model-gateway` job is in the `needs` of `ready` and `ci-ok`, and runs when the kit's settings change | A pull request that breaks the pin shows `ci-ok` red |
| 3 | A staging chat turn goes from models-service through the proxy to the fake, and its call-log row has the fake's token counts | `make stg-smoke`, and the row |
| 4 | No public route, error code, OpenAPI document or SDK file changes | `git diff` on `services/models-service/openapi.json` and `sdk/` is empty; uc-060 and uc-028 pass unchanged on the direct path |
| 5 | The page cites the proxy's source at the pinned tag for each proxy behaviour it relies on, and nothing is left marked unverified | This page |
| 6 | One real provider call has gone through the proxy before the first customer install, with a capped key and a prior yes | The call-log row, and the proxy's request count |

## Sources

[clientside]: https://docs.litellm.ai/docs/proxy/clientside_auth

| Source | Used for |
|---|---|
| [LiteLLM clientside auth][clientside] | Per-request `api_key`, the `configurable_clientside_auth_params` opt-in, `allow_client_side_credentials` |
| [LiteLLM security update, March 2026](https://docs.litellm.ai/blog/security-update-march-2026) | PyPI 1.82.7 and 1.82.8 backdoored; Docker images not affected; images signed from 1.83.0 |
| LiteLLM release 1.108.23 notes (`gh release view v1.108.23 -R BerriAI/litellm`) | The LTS line, the `lts` tag, keyless `cosign verify` with the release workflow identity, the `litellm-non_root` image |
| `gh release list -R BerriAI/litellm` | Release dates of the 1.108 LTS line |
