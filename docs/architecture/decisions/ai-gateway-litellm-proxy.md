# Model provider proxy: design

Status: draft for review, 2026-12-03. Carries out the 2026-11-30 decision in [ADR-0008](ai-gateway.md). Nothing on this
page is built.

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

## Sources

[clientside]: https://docs.litellm.ai/docs/proxy/clientside_auth

| Source | Used for |
|---|---|
| [LiteLLM clientside auth][clientside] | Per-request `api_key`, the `configurable_clientside_auth_params` opt-in, `allow_client_side_credentials` |
| [LiteLLM security update, March 2026](https://docs.litellm.ai/blog/security-update-march-2026) | PyPI 1.82.7 and 1.82.8 backdoored; Docker images not affected; images signed from 1.83.0 |
| LiteLLM release 1.108.23 notes (`gh release view v1.108.23 -R BerriAI/litellm`) | The LTS line, the `lts` tag, keyless `cosign verify` with the release workflow identity, the `litellm-non_root` image |
| `gh release list -R BerriAI/litellm` | Release dates of the 1.108 LTS line |
