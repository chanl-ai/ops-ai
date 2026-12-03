# A person retries a chat reply that failed on a busy model

Status: draft. Id: `uc-agents-4`. Service: `agents-service`. Layers: api.

Short title: A person retries a chat reply that failed on a busy model

## Story

As a person chatting with an agent, I want to retry a reply that stopped on a busy model so that it finishes without
my asking the question again.

## People

| Person | Role | Does what |
|---|---|---|
| James | builder | Asks an agent a question, sees the reply fail, and presses Retry |

## In this example

In this example we will ask the fraud agent about an account's wire limit. It assumes the model answers the question
with an account lookup and is then too busy to write the reply once, and that it answers when asked again.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | James asks a question and the reply stops part-way, saying it can be tried again | api | 1 | 1 |
| S2 | James presses Retry and the reply finishes, with his question shown once | api | 2, 3 | 3 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| A model that refuses one call as busy | **Open.** The fake provider (`services/models-service/scripts/fake_openai`) has no rule that refuses a call; the rules in `services/agents-service/tests/fixtures/chat-retry-fake-openai/script.json` name the one this use case needs (`refuse`, with a status and a count), which the fake ignores today |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James asks the fraud agent for the wire limit on an account | The reply stops with a busy-model error that can be retried; the conversation shows his question and the failed reply |
| 2 | James presses Retry on the failed reply (`POST /v1/threads/{thread}/messages/{message}/retry`) | 200, a stream of the reply |
| 3 | James reloads the conversation | One question, then one finished reply that is a new message; the failed reply is gone |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-agents-4-api.py` | failing: step 1 until the fake provider can refuse a call once, steps 2 and 3 until the retry route is built |
| ui | none | not written: the runner registers no new console layer for now |

## Non-vacuous check

Step 3, read with step 1: the conversation that showed a failed reply shows one question and one finished reply. A
retry that asks the question again shows two questions, and one that keeps the failed reply shows two replies. Seen
failing: step 1 printed `errorCode: None` (the fake provider answered instead of refusing) and step 2 printed 404.
