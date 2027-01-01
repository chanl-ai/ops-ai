# Chat retry from the failed call

Status: proposed design. Nothing on this page is built until its branch merges.

A chat reply that stops part-way on a retryable error (a model refusal that clears, a tool that was unreachable) has
no retry today except Regenerate, which runs the whole reply again and pays for every model call again. This page adds
Retry on the failed reply: the reply runs again under the same turn identity, so each model call already answered is
read back from its record, each tool write already sent returns its record, and only the call that failed is made anew.

## What exists

| Part | Where it stands |
|---|---|
| Model calls | The gateway keeps a record per tenant, thread, replay key and request hash, and answers a repeat from it (`X-Replay-Key`, `turn:<thread>:<task>`, `api/budgets.py`). Inside a chat turn the task part is the turn's id, set by `step_calls` (`graphs/metering.py`) |
| An empty answer | A reply that ended because the model sent nothing asks the model again on Retry. An empty answer the reply went on from is read back from its record, so a change made after it is not made twice (`store/replays.py` `is_last` in models-service). Words beside quick replies count as the answer, also when they only say what the agent is about to do |
| Tool writes | A write's key is built from the turn's ids (`turn_ids`), and tools-service answers a repeated key with the first result and logs a `replayed` row ([durability](../../architecture/durability-failure-and-audit.md)) |
| A worker taking over a dead reply | Runs the thread from its last checkpoint under the same turn id (`api/chat_turns.py`). This is the path Retry reuses |
| The failed reply | A `turn` event with status `failed` and an error code. The stream ends with an `error` frame whose `retryable` comes from the one error table. The console shows Retry on it, which today sends Regenerate |

## What makes the keys match

The turn id of a reply is its first run's id. A retry is a new run (its own id, lease, events and frames) that carries
the failed reply's turn id as the key of its model calls and writes. Two things must then be equal on the second attempt:

| Part | How it stays equal |
|---|---|
| Replay key | `step_calls(<turn id>)` wraps the retry, so every call names `turn:<thread>:<turn id>` as the first attempt did |
| Request hash | The retry sends the failed run's stored input as it was (history, message, settings, files), never one rebuilt from the thread, so a call answered before the failure hashes the same |
| Write keys | `turn_ids` reads the same turn id, so a write sent before the failure has the key it had and is answered from its record |
| A retry that fails again | Its run records the turn id it inherited, so Retry on that reply still keys on the first attempt's id |

If the turn id could not be carried, a retry would be a Regenerate. The id is carried in the run's stored input (`turn`)
and in the retry's queue row. The row is keyed by the retry's own run id (a row per run, queued once) and names the
inherited id in its payload (`turnId`, which a worker already reads), so a worker that takes the retry over keys its
calls on the first attempt's id and pays nothing twice. No table changes.

## What kind of run a retry is

A retry is a run of kind `retry`, whose stored input is the failed run's input plus `retries` (the failed run's id) and
`turn`. The conversation read draws a reply for it as it does for a message, but draws no question: the stored input
names the question's message id, and a second run with the same input would show the question twice. The read of
replies and the budget answer's search for the paused run both list `retry` beside `input`, `resume` and `recovery`.

Only a failed reply of an `input` or `retry` run is retried. A reply written by a `resume` (an approval decided, a
budget answered) or a `recovery` run has no stored question to run again under its own turn identity, so Retry is
refused with `not_retryable` and the console offers Regenerate there, as before.
## Route

`POST /v1/threads/{thread_id}/messages/{message_id}/retry` in the thread routes (`routers/conversations.py`), with an
optional `runId` so a dropped stream reattaches as a message's does, answered as a server-sent stream of the same
`chat.*` envelopes as a message. `message_id` is the failed reply. The route runs the same checks as sending a message
(the conversation is read by its team rule, the agent is still live), then the checks below, then starts the retry.

## Refusals

| Case | Answer |
|---|---|
| The message does not exist, or is not a reply | 404 |
| It is not the latest reply of the conversation | 409 `not_latest_reply`: a later reply has gone on from it |
| It did not fail, or its error is not retryable (an internal fault, a refused key) | 409 `not_failed` or `not_retryable`; the person sends the message again |
| The conversation's reply is still running | 409 `run_active`, from the lease the run holds |
| The failed turn's queue row is claimed under a lease that has not lapsed | 409 `turn_unfinished`: its process is still closing, or a worker took it over, and a tool write may be in flight. A queued or lapsed row does not refuse, so an install with no worker is not refused for ever |
| The reply was drawn by a resume or a recovery (after an approval or a budget answer) | 409 `not_retryable`: it has no question of its own to run again; the console offers Retry as sending the message again |
| The conversation waits on an approval or a spent budget | The refusals a message gets (`run_waiting`, `budget_paused`) |

## The failed reply's events

The failed reply's events stay in the log, as every superseded reply's do. When the retry has started, the failed
reply's message id is recorded as superseded by the retry's run, so the conversation shows the question once, then the
retry's reply where the failed one was. The retry's own message id is new, so feedback on the failed reply is not
carried over. A reload reads the same list as the stream.

## Who may retry

The same `can()` cells as sending a message, through the same thread checks (`chat.run` in the agent's team, else the
conversation's team, and the conversation's owner rule). The route checks `chat.run` itself before anything else. No role is named in code, and an API key is refused as it is for a message.

## Console

The failed reply's Retry button (composed from the existing `Alert` and `Button` of the reply's error block) calls the
retry route instead of sending Regenerate. Regenerate stays on a finished reply. The button shows only when the reply is
the latest and the thread read says `canRetry`. A failed reply that cannot be retried in place but whose failure clears
(one drawn after an approval or a budget answer) keeps a Retry button that sends the message again, as before. The live reply draws as a regenerate does: the question is not drawn twice
and the replaced reply is hidden while the retry streams. A 409 from the route shows its sentence in a toast and
leaves the failed reply as it was.

## Acceptance criteria

Each is held by a test in `services/agents-service/tests/api/test_chat_retry.py` or the use case uc-agents-4.

| Criterion | Proof |
|---|---|
| A retry repeats the answered model calls under the first attempt's keys, so the gateway replays them and pays only from the failed call | `test_a_retry_repeats_the_answered_call_under_its_key_and_body_so_the_gateway_replays_it` |
| A retry's writes go under the first attempt's keys | `test_a_retry_sends_its_writes_under_the_keys_the_first_attempt_had` |
| A reload shows the question once and the retry's reply where the failed one was | `test_a_reload_shows_the_question_once_and_the_retrys_reply_where_the_failed_one_was` |
| Each refusal answers its code and makes no model call | `test_a_retry_that_must_not_run_is_refused_with_its_code_and_makes_no_model_call`, `test_a_failed_reply_drawn_after_an_answer_or_a_recovery_is_not_retried_in_place` |
| A dead process's lapsed row does not block a retry | `test_a_reply_row_whose_claim_lapsed_does_not_block_its_retry` |
| A teammate, and an owner without `chat.run`, cannot retry | `test_a_teammate_who_cannot_send_in_the_conversation_cannot_retry_in_it`, `test_an_owner_whose_role_lost_chat_run_cannot_retry_their_own_reply` |
| A person sees the failed reply, presses Retry and gets the answer in the console | uc-agents-4 (ui layer) |

## Limits

| Not covered | Why |
|---|---|
| A retry after the conversation has gone on | Refused as `not_latest_reply`; later replies depend on the failed one's place |
| A failure that is not retryable | The cause is not transient; Retry would pay for the same failure |
| Model calls after a repeated read | A read tool repeated in the same thread by the same person within five minutes is answered from the read cache with a note added (`ops_agent_kernel/tool_cache.py`), so the next model call has a different body and the gateway makes it anew. Calls made before the first read replay; a call after one is paid again. Replaying those needs the cache note left out on a retry, which is a kernel change and is not part of this one |
| Memory extraction | It runs outside the turn's keys and writes only when a reply ends well, so a retry runs it again: its failed first attempt wrote nothing |
| A model call that was in flight when the process died | The gateway holds no answer for it; it is made anew, as a worker's takeover does |
