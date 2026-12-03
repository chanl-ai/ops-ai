# Model provider proxy: design

Status: draft for review, 2026-12-03. Carries out the 2026-11-30 decision in [ADR-0008](ai-gateway.md). Nothing on this
page is built.

Every model call already passes through our own gateway, which checks the caller's key, the alias, the budget and the
data rules, then talks to the provider itself. This design puts a small open-source proxy between our gateway and the
providers. The proxy holds no data and no keys of its own: it translates each call into the provider's own API and
retries a failed call. Our gateway keeps everything it decides today, so the console, the agents and the budgets see no
change.

## Scope

| In (phase 1) | Out | Later |
|---|---|---|
| The proxy as its own container, pinned by image digest and signature, in local compose, one CI job and staging | The proxy's database, its virtual keys, budgets, spend logs, admin UI and guardrails | Cross-model failover, once an alias has test evidence for its second model (ADR-0008 "Phase 1 vs later") |
| models-service sends every non-scripted chat and embedding call to the proxy's OpenAI-compatible route | Moving budgets, replay or the call log out of models-service | Calling Anthropic and Gemini through the proxy's native adapters instead of their OpenAI-compatible endpoints |
| Retries and same-model fallbacks in the proxy's committed config | Testing a key and listing an account's models (stay direct, see D5) | Running the proxy on cloud boxes, which have no Docker (D1) |
| Supply-chain checks: digest pin, signature check, Dependabot, no `litellm` in `uv.lock` | Any change to who may do what | Mutual TLS between models-service and the proxy in customer installs |

## Traceability

| Item | How this serves it |
|---|---|
| Model-traffic mandate (problem statement) | One egress point for model traffic stays models-service; the proxy is reachable only from it |
| ADR-0008 day-one table: "Retries and timeouts" | Moved from "later" in `docs/services/models-service/overview.md:189` into the proxy's config |
| ADR-0008: "failover only to aliases that have evidence" | Phase 1 allows fallback only to another deployment of the same model (D3) |
| Platform rule "a service never holds a provider key" (`docs/architecture/platform-choices.md:35`) | Provider keys stay sealed in models-service and travel per request; the proxy never stores one |

## Today, reproduced (read from code on develop at `9e14ac01d`)

| Step | Where |
|---|---|
| Every agent, workflow, knowledge and document call reaches models-service on `POST /v1/models/chat/completions` or `/v1/models/embeddings` | `docs/architecture/service-map.md:22`, `deploy/fly/staging/apps.py:116` |
| The gate checks key, budget, alias kind, sensitivity and images, and fixes the price from the alias row | `services/models-service/src/ops_models/app.py:2040` to `:2062` |
| The provider key is read from the account's sealed store (or the shared scope) per call | `app.py:2070` to `:2082`, `services/models-service/src/ops_models/provider_keys.py` |
| An adapter is picked from the registry entry and talks to the provider over one `httpx` client with a 60 second timeout | `app.py:2085`, `providers.py:567` (`provider_for`), `providers.py:563` (`ADAPTERS`), `app.py:658`, `packages/ops_service_kit/src/ops_service_kit/settings.py:84` |
| Adapters: OpenAI-compatible (OpenAI, Anthropic and Gemini through their OpenAI-compatible endpoints, vLLM, Ollama), Azure OpenAI, Bedrock (SigV4, unverified against a real account), scripted | `providers.py:309`, `:432`, `:487`, `:199` |
| A provider refusal never quotes a 401 or 403 body, since it can echo the key | `providers.py:332` to `:341` |
| A stream reads its first chunk before answering 200, and writes one error row if it breaks later | `app.py:2180` to `:2215` |
| No retry and no fallback anywhere in models-service; the agent loop asks again | `docs/design/agents-v2/model-gateway.md` ("Must not own: retries and fallback order") |
| Testing a key and listing models go to the provider directly through `PublicFetch` | `services/models-service/src/ops_models/key_check.py:1` to `:10` |
| Dev, CI use cases and staging reach the fake OpenAI (`fake_openai`) as an OpenAI-compatible connection; unit tests and most use cases use the in-process scripted adapter | `scripts/stack.sh:205`, `deploy/fly/processes.toml` (`[process.fake]`), `.github/workflows/ci.yml:533` |

Where today's behaviour stops: models-service is both the policy gateway and the HTTP client of every provider. Adding
a provider API, retries or a second deployment means writing adapter code in models-service.

## Parts that already do this job

| Job | Owner today | After |
|---|---|---|
| Keys, aliases, budgets, replay, call log, sensitivity and image clearance | models-service (`app.py`, `store/`) | Unchanged, sole owner |
| Translating to each provider's API | `providers.py` adapters | The proxy. The `scripted` adapter stays; the three HTTP adapters stay only as the dev path of D1 |
| Retries | Nobody (the loop asks again) | The proxy, for fast failures only (see "Retries and fallbacks") |
| Fallback | Nobody | The proxy, same model only (D3) |
| Model prices and context sizes | `catalog/models.json`, refreshed from LiteLLM's price table by `scripts/sync_catalog.py:25` | Unchanged. The proxy's own cost numbers are ignored |
| Key test and model list | `key_check.py` | Unchanged (D5) |
| Image pins and their updates | `deploy/fly/Dockerfile:18` to `:21` (digest-pinned bases), `.github/dependabot.yml` docker entry | One more pinned image, watched the same way |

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
        P->>X: provider API call (retry on a fast failure)
        X-->>P: answer
        P-->>M: OpenAI-shaped answer, served model, attempt headers
        M->>M: check served model equals the alias's model
    end
    M->>M: settle spend, write call-log row
    M-->>C: answer under the alias name
```

## Changes per layer

| Layer | File | Change |
|---|---|---|
| Settings | `packages/ops_service_kit/src/ops_service_kit/settings.py` (beside `models_fake_openai_url`, `:446`; checks at `:799`) | `models_gateway_url: str \| None`, `models_gateway_key: SecretStr \| None` (env `OPS_MODELS_GATEWAY_URL`, `OPS_MODELS_GATEWAY_KEY`). Outside dev, start-up refuses when the URL is unset or not on a private address (D1) |
| Adapter | `services/models-service/src/ops_models/providers.py` | New `GatewayProvider(OpenAICompatibleProvider)`: posts to `{gateway}/v1/chat/completions` and `/v1/embeddings` with the master key as bearer, `model` as `<prefix>/<model id>`, and the connection's `api_key`, `api_base`, `api_version` (Azure) or AWS pair and region (Bedrock) in the body. Keeps `_answered` (`:332`): a 401 or 403 body is never read |
| Adapter choice | `providers.py:567` (`provider_for`), `:563` (`ADAPTERS`) | With a gateway URL set, every entry except `scripted` builds a `GatewayProvider`; without one (dev only) today's adapters run |
| Registry | `services/models-service/src/ops_models/registry.py:97` (`ProviderEntry`), `registry/providers/*.json` | New field `gateway_prefix` (`openai`, `azure`, `bedrock`); `scripted.json` has none. Phase 1 sends Anthropic and Gemini as `openai/` with their OpenAI-compatible base, so their behaviour does not change |
| Served-model check | `app.py:2218` (complete) and `:2186` (stream, first chunk) | The proxy's `model` field (or its model-id header, **unverified** name) must equal the alias's model id; otherwise refuse with 502 `wrong_model_served`, write the row with the served model, release the reservation |
| Timeout | `app.py:658`, `settings.py:84` | `PROVIDER_WAIT_S` stays 60 and stays the outer deadline. The proxy's per-attempt timeout is set below it (see table) |
| Proxy image | new `deploy/model-gateway/Dockerfile` | One line `FROM ghcr.io/berriai/litellm-non_root:<tag>@sha256:<digest>` plus `COPY config.yaml`. The one place the pin lives; compose, CI and Fly build from it |
| Proxy config | new `deploy/model-gateway/config.yaml` | Wildcard model groups per prefix, retry policy, timeouts, fallbacks; no secret. Shown below |
| Local compose | `deploy/compose/compose.yaml` | Service `model-gateway` under profile `gateway`, built from the Dockerfile above, port bound to `127.0.0.1` only, `extra_hosts: host.docker.internal:host-gateway` so it reaches the fake OpenAI on the host. `make up OPS_MODEL_GATEWAY=1` starts it and sets the two settings (`scripts/stack.sh:205`) |
| Full compose install | `deploy/compose/app.yaml` (`models` at `:138`) | `model-gateway` service on the internal network, no published port; `models` gets the two settings |
| CI | `.github/workflows/ci.yml` | New job `model-gateway`, run when `services/models-service/**`, `deploy/model-gateway/**` or the compose file changes: `cosign verify` the base image, build, start proxy plus fake OpenAI plus models-service, run the tests in "Acceptance tests". The four use-case shards (`ci.yml:477`) are unchanged (D1) |
| Boxes | `scripts/box-setup.sh` | No change in phase 1: a box has no Docker (`docs/architecture/cloud-boxes.md:3`), so it runs the dev path (D1) |
| Fly staging | `deploy/fly/staging/apps.py` (table at `:159`), generated `deploy/fly/staging/model-gateway.toml`, `deploy/fly/processes.toml` | An internal-only app built from `deploy/model-gateway/Dockerfile`, no public service, reached at its `.internal` address (D2). The runtime machine's `models` process gets `OPS_MODELS_GATEWAY_URL`; the fake OpenAI listens on the private address so the proxy can reach it |
| Supply chain | `.github/dependabot.yml`, new check in `scripts/check_model_gateway.py` | Add `/deploy/model-gateway` to the docker entry's `directories`. The check fails on: no digest, a tag in 1.82.7 or 1.82.8, `litellm` in `uv.lock`, `allow_client_side_credentials: true`, a fallback that crosses prefixes, retry budget over the outer deadline |
| Docs | `docs/services/models-service/overview.md`, `docs/architecture/service-map.md:22`, `docs/deploy/fly-staging.md` | The proxy, its settings and how to run it |

## Proxy config (phase 1)

```yaml
# deploy/model-gateway/config.yaml: no secrets. Provider keys arrive in each request from models-service.
model_list:
  - model_name: "openai/*"
    litellm_params: { model: "openai/*", configurable_clientside_auth_params: ["api_base"] }
  - model_name: "azure/*"
    litellm_params: { model: "azure/*", configurable_clientside_auth_params: ["api_base", "api_version"] }
  - model_name: "bedrock/*"
    litellm_params: { model: "bedrock/*" }   # AWS pair per request: unverified, spike first (open question 3)
router_settings:
  num_retries: 1
  timeout: 50            # per attempt; models-service waits 60
  stream_timeout: 50
  retry_policy:
    TimeoutErrorRetries: 0
    RateLimitErrorRetries: 1
    InternalServerErrorRetries: 1
    BadRequestErrorRetries: 0
    AuthenticationErrorRetries: 0
    ContentPolicyViolationErrorRetries: 0
  fallbacks: []          # same-model entries only, added per install (D3)
litellm_settings:
  turn_off_message_logging: true
  callbacks: []
  drop_params: false
general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
```

The setting names follow the proxy's documentation for the pinned line; each is checked against that version when the
config is first loaded in the CI job (open question 2).

## How keys reach the proxy without a file

| Secret | Held by | Reaches the proxy as | Never |
|---|---|---|---|
| Provider keys (per account, and the install's shared default) | models-service's sealed store (`provider_keys.py`, `OPS_SECRETS_KEY`) | `api_key` (or the AWS pair) in the body of each request, over loopback (compose), the private network (Fly `.internal`, WireGuard) or the cluster network | In `config.yaml`, in the proxy's environment, in an image, on disk |
| Proxy master key | The deploy's secret store: Fly secret `LITELLM_MASTER_KEY` on the proxy app and `OPS_MODELS_GATEWAY_KEY` on the runtime app; the laptop's secret manager for a laptop stack; a random value per CI run | Environment variable read by `os.environ/` | In a committed file or a log line |

The proxy's documentation says a request-body `api_key` replaces the configured key for that request only, and an
`api_base` is accepted only on a deployment that lists it in `configurable_clientside_auth_params`
([clientside auth][clientside]). The proxy-wide switch `allow_client_side_credentials` stays off, and the check script
refuses it. The `api_base` a request may name is the connection's base URL, which an account admin already sets today;
the proxy reaches the same hosts models-service reaches now, so its outbound network rule is models-service's rule
moved to the proxy.

## Retries and fallbacks

| Rule | Why |
|---|---|
| Retry once on a rate limit or a 5xx that came back, never on a timeout or a refusal | Those fail fast and the provider bills nothing for them; a timed-out attempt may still be billed, and a second one could finish after models-service has given up |
| Per-attempt timeout 50 s inside models-service's 60 s | A retry still fits only for fast failures; a slow attempt ends at 50 s and models-service answers `provider_timeout` |
| A stream is never retried after its first chunk reached models-service | models-service has already answered 200 (`app.py:2183` to `:2188`); a second attempt would send a second answer. **Unverified** that the proxy holds to this; a test proves it (test 8) |
| Fallback only to another deployment of the same model id under the same prefix | Price, sensitivity and image clearance come from the alias row before the call (`app.py:2040`); the same model keeps them true. A different model needs the alias's evidence first (ADR-0008) |
| The loop's own "ask again" stays | `docs/design/agents-v2/model-gateway.md` keeps retries out of models-service; the proxy's retries sit below one ask, so one ask is still one reservation and one settle |

This narrows the existing design's "must not own retries and fallback order" to models-service only: the proxy owns
transport retries of a single ask, which models-service does not see. No conflict with the budget design remains,
because the reservation covers the ask and the settle uses the final answer's usage.

## The scripted model

| Where | Double | Reaches the proxy |
|---|---|---|
| Unit tests, service tests, most use cases, the agents kernel tests | `ScriptedProvider` in process (`providers.py:199`), alias on the `scripted` connection | No. `provider_for` never builds a gateway provider for it, so these tests need no container |
| CI job `model-gateway`, staging, a laptop with `OPS_MODEL_GATEWAY=1` | `fake_openai` (`services/models-service/scripts/fake_openai/app.py`) as an OpenAI-compatible connection behind the proxy | Yes: models-service → proxy → fake, the same route a real provider takes |
| Boxes and the CI use-case shards | `fake_openai` through today's direct adapter (dev path, D1) | No |

## Decisions

| # | Question | Options | Recommendation |
|---|---|---|---|
| D1 (owner) | Where the proxy is required | A. Required outside dev; dev uses it when `OPS_MODELS_GATEWAY_URL` is set, else today's adapters. B. Required everywhere, dev included, which needs a non-Docker way to run it on boxes (a hash-pinned PyPI install in its own venv, the channel that was backdoored) | **A.** Boxes have no Docker, and B brings the PyPI channel back. Cost: the three HTTP adapters stay as a dev-only second path until boxes can run the image; the CI job and staging exercise the proxy on every relevant change |
| D2 (owner) | How the proxy runs on Fly staging | A. Its own internal-only Fly app (a new app needs an owner yes). B. A sidecar container in the runtime machine (Fly's multi-container machines, **unverified** for our deploy). C. Copy the proxy's files into the runtime image (its base image differs from ours, so its Python would not run) | **A.** Same shape as the existing per-image `fake` app (`deploy/fly/staging/fake.toml`); 256 MB, no public port |
| D3 (owner) | What a fallback may switch to in phase 1 | A. Another deployment of the same model only. B. Any model listed in the config | **A.** B changes price, data clearance and evidence behind the alias's back; ADR-0008 asks for evidence per alias first |
| D4 | Which proxy release line | The LTS line (1.108.x, image `litellm-non_root`, signed keylessly by the project's release workflow) or the latest line (1.112.x) | **LTS, non-root image.** Pin the newest 1.108.x patch that is at least 30 days old when the builder pins it (the repo's cooldown in `.github/dependabot.yml`); 1.108.0 (2026-11-04) is the first that qualifies, from 2026-12-04. Security updates skip the cooldown |
| D5 | Key test and model list | Through the proxy, or stay direct | **Direct.** They are not completions, the proxy has no generic "list this account's models", and `key_check.py` already limits where a key may go |
| D6 | Provider keys to the proxy | Per request from models-service, or in the proxy's environment | **Per request.** Keys are per account and sealed; an environment key would be the install's only key and a second owner |
| D7 | The proxy's cost numbers | Use them, or keep models-service's prices | **Keep ours.** Prices are per alias version and already priced on every row |

## Security, audit and evidence

| Topic | Rule |
|---|---|
| Who may | No new "who may". The proxy is reachable only by models-service with the master key; no person or other service calls it, and no `ops_access` cell is added. Every existing cell (`settings.manage` for connections, keys and aliases) is unchanged |
| Logged | models-service's call-log row is unchanged and stays metadata only. The proxy runs with message logging off and no callbacks, so it writes no prompt, completion or key |
| Evidence | An alias version's evidence names the model it was tested on; D3 keeps that model the one that answers |
| Network | Proxy port: loopback in compose, no `[[services]]` on Fly, an internal service in Kubernetes. Outbound: the provider hosts models-service reaches today |

## Non-functional

| Item | Target |
|---|---|
| Added latency | Under 20 ms at the median per call on the same machine or private network (measured in the CI job, reported, not gated) |
| Memory | 256 MB Fly machine; raise only on a measured out-of-memory |
| Availability | Proxy down is a 502 `provider_unreachable` per call, as an unreachable provider is today; Fly restarts the machine |

## Failure modes and one test each

| # | Failure mode | Layer | Test | Revert to see it fail |
|---|---|---|---|---|
| 1 | A provider key appears in the proxy's output | CI job | Send a call with a canary key through proxy to fake; scan the proxy's stdout and stderr for the canary | Set `turn_off_message_logging: false` and log level debug |
| 2 | A provider's 401 body (which can echo the key) reaches the caller or our log | api | Fake answers 401 with the canary in its body; the response and the models-service log hold no canary, code `provider_auth_failed` | Read the body in `_answered` |
| 3 | A key goes to another provider's host on fallback | static check | `check_model_gateway.py` refuses a fallback across prefixes and `allow_client_side_credentials: true` | Add `{"openai/*": ["azure/*"]}` to `fallbacks` |
| 4 | Proxy down | api | Gateway URL on a closed port: 502 `provider_unreachable`, one error row, the budget reservation released | Let the connect error escape as a 500 |
| 5 | Wrong model served | api | Fake answers with another model id: 502 `wrong_model_served`, row records the served model | Remove the served-model check |
| 6 | Proxy open to callers without the master key | CI job | A call without the key, or with a wrong one, gets 401 | Unset `master_key` |
| 7 | Retries outlast models-service's wait, so a paid answer is never settled | static check | `(retries + 1) × timeout` for timeout-class errors, and the timeout itself, stay under `PROVIDER_WAIT_S` | Set `TimeoutErrorRetries: 1` |
| 8 | A stream is retried after its first chunk, sending two answers | CI job | Fake breaks a stream after one chunk: the caller gets one error event and one error row, and the fake sees one request | Raise `stream_timeout` retries |
| 9 | Supply chain: an unpinned, unsigned or backdoored image, or `litellm` added to a Python project | static check plus CI job | `check_model_gateway.py` refuses a missing digest, tags 1.82.7 or 1.82.8, and `litellm` in `uv.lock`; the CI job runs `cosign verify` before building | Drop the digest from the Dockerfile |
| 10 | The scripted model starts needing the proxy | api | With the gateway URL on a closed port, a call on a scripted alias still answers | Build a gateway provider for `scripted` |
| 11 | An install outside dev starts with no proxy and talks to providers directly | unit | Settings with `environment=staging` and no gateway URL refuse to load, naming `OPS_MODELS_GATEWAY_URL` | Remove the check |

Eleven tests for a large change (budget 15). Tests 1, 6 and 8 need the container and run only in the `model-gateway`
CI job; 3, 7 and 9 are one script with its self-test; 2, 4, 5 and 10 go through models-service's public route with
the fake behind a real proxy in that job, and with the gateway URL pointed at the fake directly in unit runs.

## Acceptance tests

| Check | Proof |
|---|---|
| A staging chat turn goes models-service → proxy → fake | `make stg-smoke` passes, and the proxy app's log shows the request count rising with no prompt text |
| A laptop stack with `OPS_MODEL_GATEWAY=1` answers a chat on the fake alias | `make usecase-test UC=uc-028 LAYER=api` on that stack |
| The CI job is red when the pin, the config or a test above is broken | Each "revert" in the table, once, with the red line in the PR |

## Open questions

1. D1, D2 and D3 above need an owner answer; D2's "A" creates a Fly app.
2. Each setting name in the config (retry policy keys, `stream_timeout`, the model-id response header) is checked against the pinned 1.108.x release when the CI job first loads it; any that differ are renamed there, not here.
3. Bedrock through the proxy with the AWS pair per request is **unverified**: the clientside opt-in list documents `api_base`, `base_url` and `model_id`. If a spike shows the pair cannot travel per request, Bedrock stays on the direct adapter and is listed as a gap.
4. Whether the proxy retries a stream after its first byte is **unverified**; test 8 decides it, and if it does retry, stream retries go to 0.

## Sources

[clientside]: https://docs.litellm.ai/docs/proxy/clientside_auth

| Source | Used for |
|---|---|
| [LiteLLM clientside auth][clientside] | Per-request `api_key`, the `configurable_clientside_auth_params` opt-in, `allow_client_side_credentials` |
| [LiteLLM security update, March 2026](https://docs.litellm.ai/blog/security-update-march-2026) | PyPI 1.82.7 and 1.82.8 backdoored; Docker images not affected; images signed from 1.83.0 |
| LiteLLM release 1.108.23 notes (`gh release view v1.108.23 -R BerriAI/litellm`) | The LTS line, the `lts` tag, keyless `cosign verify` with the release workflow identity, the `litellm-non_root` image |
