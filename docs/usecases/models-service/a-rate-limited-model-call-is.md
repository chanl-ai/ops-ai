# A rate-limited model call is retried and answered once

Status: retired 2026-12-04: retries happen only on non-stream model calls (document extraction, scorecard judging and embeddings); an agent's chat turn streams, and a stream is not retried. Those calls authenticate with a service's model key, which no signed-in person (`client(service, role, run)`) can hold, and no target serves a provider that rate-limits on request. The same steps run through the real completions route in models-service `tests/test_litellm_provider.py` (a 429 retried after its Retry-After and logged as one call, a limit that holds passes the provider's wait through, a refused request not retried). Kept as the record of the behaviour. Id: `uc-992`. Service: `models-service`. Layers: api.

Short title: A rate-limited model call is retried and answered once

## Story

As an account admin, I want a non-stream model call the provider briefly rate-limits (a document extraction, a
scorecard judgement, an embedding) to be sent again and answered, so that it does not fail on a limit that clears in a
second. An agent's chat turn streams and is not retried.

## People

| Person | Role | Does what |
|---|---|---|
| Account admin | admin | Connects an OpenAI-compatible provider and adds aliases on it |
| documents-service | service | Calls the alias with its model key, as an extraction does |

## In this example

In this example models-service, which sends openai-compatible calls through LiteLLM, runs against the fake OpenAI, whose
`throttled-<n>-` models answer 429 (Retry-After 0) on their first n requests, then answer. It assumes the default of
two retries.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A call rate-limited once is retried and answered | api | 1-2 | 2 |
| S2 | A call rate-limited past its retries reaches the caller as a 429 with the provider's Retry-After | api | 3 | 3 |
| S3 | The call log counts the retried call once | api | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL | `make db-up` |
| Free use-case ports | models from the runner; the fake OpenAI on a free port the script picks |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Connect the fake as an `openai-compatible` provider; add an alias on `throttled-1-<tag>` | 201 each |
| 2 | Complete on that alias with the dev runtime key | 200, the fake's answer |
| 3 | Add an alias on `throttled-9-<tag>` and complete on it | 429 `provider_rate_limited`, `Retry-After: 0` |
| 4 | List the call log for the first alias | One row, `ok`; the retried attempt is not listed |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | none; retired, see Status | retired |

In the console: none; the setting is off by default and has no screen.

## Non-vacuous check

Step 2: with LiteLLM's retries at 0 (`OPS_MODELS_LITELLM_RETRIES=0`), the same call answers 429. Step 3
proves the fake keeps limiting past two retries, so step 2's answer came from a retry.
