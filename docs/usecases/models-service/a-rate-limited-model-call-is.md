# A rate-limited model call is retried and answered once

Status: retired 2026-12-04: an agent's chat turn streams and is retried until its first chunk, but it calls the alias with agents-service's model key, which no signed-in person (`client(service, role, run)`) can hold, and no target serves a provider that rate-limits on request. The steps below run through the real completions route in models-service `tests/test_litellm_provider.py`: `test_a_stream_refused_before_its_first_chunk_is_retried_and_charged_once` (a turn's stream refused 429 before any chunk is sent again, answered and charged once), `test_a_stream_that_fails_after_its_first_chunk_is_never_sent_again`, `test_a_rate_limit_is_retried_after_its_wait_and_counted_as_one_call` and `test_a_retry_after_past_the_deadline_ends_the_call`. Kept as the record of the behaviour. Id: `uc-992`. Service: `models-service`. Layers: api.

Short title: A rate-limited model call is retried and answered once

## Story

As an agent builder, I want a model call the provider briefly rate-limits to be sent again and answered, so that my
agent's turn does not fail on a limit that clears in a second. A turn streams, so it is sent again only before its
first chunk: once part of the answer has reached the caller, a failure ends the turn rather than answer twice.

## People

| Person | Role | Does what |
|---|---|---|
| Account admin | admin | Connects an OpenAI-compatible provider and adds aliases on it |
| agents-service | service | Calls the alias with its runtime key and streams, as an agent's turn does |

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
| 2 | Stream a completion on that alias with the dev runtime key | 200, the fake's answer, then `[DONE]` |
| 3 | Add an alias on `throttled-9-<tag>` and complete on it | 429 `provider_rate_limited`, `Retry-After: 0` |
| 4 | List the call log for the first alias | One row, `ok`; the retried attempt is not listed |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | none; retired, see Status | retired |

In the console: none; retries are on by default (`OPS_MODELS_LITELLM_RETRIES`, 2) and have no screen.

## Non-vacuous check

Step 2: with LiteLLM's retries at 0 (`OPS_MODELS_LITELLM_RETRIES=0`), the same call answers 429. Step 3
proves the fake keeps limiting past two retries, so step 2's answer came from a retry.
