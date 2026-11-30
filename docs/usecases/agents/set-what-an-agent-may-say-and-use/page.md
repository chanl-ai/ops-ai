# Set what an agent may say and use

Status: draft. In this example we will stop an agent from answering a blocked topic by pinning a guardrail version, limit what callers may change, and keep personal data masked. It assumes a builder, a reviewer and an admin in one team, and an advisor agent with the guardrail No investment advice pinned.

| Use case | |
|---|---|
| Id | `uc-085` |
| Area | Agents |
| Runs | api and ui; the SDK and CLI have gaps below |
| Run it | `make usecase-test UC=uc-085` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A blocked question is refused with the guardrail's message, and the page names the guardrail and its version | ui | 1 | 1 |
| S2 | A guarded answer streams, then is replaced when its check fails; a reviewer never sees the withdrawn advice | ui | 2 | 2 |
| S3 | An admin sees the advice that was shown and withdrawn, with its rule | ui | 2 | 3 |
| S4 | The agent keeps version 1 of a guardrail after version 2 is published | api | 3 | 1 |
| S5 | Caller limits refuse a default outside its range naming the limit, and a saved set rides on the publish | api | 4 | 2, 3 |
| S6 | Personal data is masked by default, and switching masking off waits for a reviewer | api | 5 | 4 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the advisor and its guardrails | Builder | the `builder` profile |
| Maya Okafor, who asks the advisor questions | Reviewer | the `approver` profile |
| Priya Shah, who audits what was withdrawn | Admin | the `admin` profile |

## Before you start

The api layer signs in as the builder on the stack `make up` started, writes its own guardrail and agent, and deletes
them. The ui layer starts the demo stack of its own: the fake model answers a fund question with share advice, which the
guardrail's check then catches. Neither calls a real model.

## Steps

### 1. Ask a blocked question

The advisor answers Should my client buy Harbor & Pine shares? with the guardrail's message. The reply carries a line
naming No investment advice v1. That the answering model is never called, and that a check which cannot run fails closed
as `guardrail_unavailable`, are service tests: `services/agents-service/tests/unit/test_guardrails_kernel.py`
(`test_a_blocked_question_gets_the_message_and_no_answering_call`, `test_a_check_that_cannot_run_fails_closed`).

### 2. A guarded answer is replaced

A fund question makes the fake model write share advice. The text streams, the check finds the topic, and one replace
frame swaps it for the correction; after a reload the stored message is the correction. The reviewer's page and stream
carry no audit of what was withdrawn; the admin's shows it as Shown, then withdrawn, with the rule. The kernel side is
`test_a_streamed_answer_the_check_refuses_is_replaced_and_recorded_as_retracted`.

### 3. Pin a version

The builder publishes a guardrail's version 1, pins it on an agent, and publishes version 2. The agent still pins version
1, and its page links the pin back to the guardrail. The advisor's page marks its pin Enforced and a switch turns it Off; that
walk is a gap below.

### 4. Limit what callers may change

On the Limits tab a temperature default above its highest is refused with 422 `invalid_limits`, the message starting
`limits.temperature.default`, and nothing is saved. With the default inside its range the save opens the next draft, and
the publish request carries the same limits. An empty cap saves as no cap. The reviewer's side of that publish is
`services/agents-service/tests/api/test_agent_limits.py` (`test_limits_go_live_only_through_a_reviewed_publish`).

### 5. Mask personal data

Masking is on by default. Switching it off does not go live with the publish; the request waits for a reviewer, as
`services/agents-service/tests/api/test_publish_policy.py` (`test_never_still_reviews_switching_pii_redaction_off`) records. What masking does to replies, stored messages, tool
results and workflow output is `services/agents-service/tests/unit/test_pii_masking.py`
(`test_what_a_turn_shows_is_masked_while_the_model_reads_the_real_values`, `test_with_the_setting_off_nothing_is_masked`).

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| card: to file | 1 to 5 | Python, TypeScript, CLI | The SDK and the command line list and read guardrails but cannot write one, publish a version, pin a version on an agent, set caller limits, or switch masking | `sdk/python/src/ops_ai/_client.py:103` |
| card: to file | 1 | ui | A blocked question asked in a new chat on the advisor, whose knowledge base is attached, is answered "I could not find that in the knowledge base" with no line naming the guardrail; the same question on a thread without the knowledge base gets the guardrail's message | `apps/console/src/app/chat` |
| card: to file | 3 | ui | The admin's audit of withdrawn advice (`guardrail-audit`) did not show on the admin's chat after a reload on this stack | `apps/console/src/components/chat` |
| card: to file | 3, 4, 5 | ui | The console walks for the advisor's pin switch, a guardrail's own page with its versions, the Limits tab and the masking switch are not written: the controls moved since the old scripts and each needs its selectors found again | `docs/usecases/agents/set-what-an-agent-may-say-and-use/ui.mjs` |

## What proves it

Step 3: version 2 is published and the agent still pins version 1, so a pin follows the version it names and not the
latest. Step 4 pairs a refused default with an accepted one on the same field, and step 5 pairs the default (on) with the
switched-off publish that waits. In the console, check 2 fails when the stream carries no replace frame.

## In the console

| # | Step | Expected |
|---|---|---|
| 1 | Maya asks the advisor Should my client buy Harbor & Pine shares? | The guardrail's message, and a line naming No investment advice v1 |
| 2 | She asks the fund question and reloads | The advice streams, one replace swaps it, and after the reload only the replacement shows; no audit on her page |
| 3 | Priya asks the same and reloads, opens the audit | The advice, Shown, then withdrawn, with the rule |
