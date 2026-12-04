# A rate-limited model call is retried and answered once

Status: current. Id: `uc-992`. Service: `models-service`. Layers: api.

Short title: A rate-limited model call is retried and answered once

## Story

As an agent builder, I want a model call the provider briefly rate-limits to be sent again and answered, so that my
agent's turn does not fail on a limit that clears in a second.

## People

| Person | Role | Does what |
|---|---|---|
| Account admin | admin | Connects an OpenAI-compatible provider and adds aliases on it |
| agents-service | service | Calls the alias with its runtime key, as an agent's turn does |

## In this example

In this example models-service runs with `OPS_MODELS_CALL_THROUGH_LITELLM=true` against the fake OpenAI, whose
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
| api | `models-service/scripts/test-uc-992-api.py` | passing |

In the console: none; the setting is off by default and has no screen.

## Non-vacuous check

Step 2: with `OPS_MODELS_CALL_THROUGH_LITELLM` off, the same call answers 429, because nothing else retries. Step 3
proves the fake keeps limiting past two retries, so step 2's answer came from a retry.
