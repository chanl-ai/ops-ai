# A person retries a chat reply that failed on a busy model

Status: draft. Id: `uc-agents-4`. Service: `agents-service`. Layers: api, ui.

Short title: A person retries a chat reply that failed on a busy model

## Story

As a person chatting with an agent, I want to retry a reply that stopped on a busy model so that it finishes without
my asking the question again.

## People

| Person | Role | Does what |
|---|---|---|
| James | builder | Asks an agent a question, sees the reply fail, and presses Retry |

## In this example

In this example we will ask an agent a question the model answers with a tool search. It assumes the model is then
too busy to write the reply once, and that it answers when asked again.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | James asks a question and the reply stops part-way, saying it can be tried again | api | 1 | 1 |
| S2 | James retries the failed reply and it finishes, with his question shown once | api | 2, 3 | 3 |
| S3 | James sees Retry on the failed reply in the chat, presses it and reads the finished reply | ui | 1, 2 | 2 |
| S4 | James reloads the chat and sees his question once, on a desktop and on a phone | ui | 3, 4, 5 | 3 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| A model that is busy once | The fake provider's `refuse` rule (`services/models-service/scripts/fake_openai/app.py`): the demo rules (`services/models-service/seed/demo-fake-openai/script.json`) answer a question starting "retry check" with a tool search, then refuse the next call once per question with 429 |
| api: the running stack on this change | The api script reaches the stack `make up` started, whose model must be the fake provider on these rules |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James asks an agent a "retry check" question | The reply stops with a busy-model error; the failed reply says it can be retried (`canRetry`) and the chat shows Retry on it |
| 2 | James presses Retry on the failed reply (`POST /v1/threads/{thread}/messages/{message}/retry`) | The reply runs again and finishes; Retry is gone |
| 3 | James reloads the conversation | One question, then one finished reply that is a new message; the failed reply is not shown |
| 4 | ui: James opens the same conversation 390 wide | The conversation does not scroll sideways |
| 5 | ui: the page raised no errors | None |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-agents-4-api.py` | written |
| ui | `agents-service/scripts/test-uc-agents-4-ui.mjs` | written |

## Non-vacuous check

Step 3, read with step 1: the conversation that showed a failed reply shows one question and one finished reply. A
retry that asks the question again shows two questions, and one that keeps the failed reply shows two replies. Seen
failing with the fake provider's refusal taken out of the rules: step 1 found no failed reply and no Retry.
