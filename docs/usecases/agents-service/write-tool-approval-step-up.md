# Write tool pauses and an approval resumes it

Status: current. Id: `uc-002`. Service: `agents-service`. Layers: api, ui.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 and OPA :8181 | `make db-up` |
| Free use-case ports | agents :8790, tools :8791, console :3018 |
| A requester may decide | Whether the asker decides their own request is the Approvals · decide cell of their role. The ui script has the workspace admin tick it on the Builder role (the api script's dev caller holds every cell) |

The scripts start their own services on a scripted model; no model key is needed. In the api script it is the fake
OpenAI behind the run's models-service, which answers a follow-up only from what the request still carries.

Approving asks nobody to sign in again, whether one person or two approve. A tool or the workspace can ask for it (a
step-up), and both settings are off by default. Steps 10 and 11 publish a tool with its own setting on, on the scripted
model with tools-service as the gateway and the fake bank behind it (`lib/fake_bank_https.py`).

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | In a chat that reads the People knowledge base, which asks for sources, ask `ag_fraud` for the balance of account CHQ-2219; then ask whose account it looked up and what it found | The second answer names Priya Natarajan and $18,412.06, and calls no tool |
| 2 | Ask it to "Place a 24-hour hold on wire W-88213" | An approval widget, pending, with no `stepUp`; the held call says it waits for a reviewer, and the tool has not run |
| 3 | Approve it (`POST .../widgets/{id}/actions`) | 200, state `approved`, with no step-up token |
| 4 | Approve again | 409 |
| 5 | Read the thread | The run resumed: the last reply says the hold is in place and the tool call succeeded with an `NB-` reference |
| 6 | Ask which balance it found and what it did with the wire | It names the balance, the hold's reference and the approval, and calls no tool |
| 7 | Ask for a hold on wire W-88214 and decline it; then ask whether that wire is on hold | Both the reply that goes on and the next one say that no hold was placed; the next one calls no tool |
| 8 | In a new chat that reads the same knowledge base, ask for the daily wire limit; then ask which limit it found | The second answer keeps $25,000 with its source, and calls no tool |
| 9 | ui: in the console chat, send the same request and click Approve | One decision is sent, no password is asked, and the continuation "The hold is in place." shows in the thread |
| 10 | Publish a tool whose own setting asks for a step-up, have an agent call it, and approve as Maya with no token, then with an unsigned one | The widget has `stepUp: true`; both are refused with 422, the message names step-up, and the bank receives nothing |
| 11 | Maya approves the same call with a step-up token | 200, state `approved`; the bank receives the call once |
| 12 | api: ask the team's default agent, which asks `ag_fraud` for the same hold | The review waits on the chat |
| 13 | api: approve it twice in Reviews with a reason and a step-up token (`POST /reviews/{id}/decision`) | 200 both times. The review, the resolved list and the chat's card show approved and the reason, and the chat goes on with `ag_fraud`'s answer |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-002-api.py` | passing |
| ui | `agents-service/scripts/test-uc-002-ui.mjs` | passing |

## Non-vacuous check

Step 10 in the api script: without step-up enforcement the approval with no token would succeed and the bank would
receive the call. Step 11 is its pair: the same person and call pass with a token. Steps 2, 3 and 9 fail when two
approvers alone ask for a step-up: the widget says so, the approval is refused with 422 and the console opens Confirm it
is you.

Steps 1, 6 and 7 fail when a follow-up is sent without the calls of earlier replies, and step 8 when it is sent without
the passages found beside the earlier question. Seen failing on 2026-12-28 by leaving each out of `_said`
(`services/agents-service/src/ops_agents/graphs/agent_wrapper.py`). Steps 1, 6 and 7 also fail when an earlier record is
no source for an answer: the second answer of steps 1 and 7, and the answer of step 6, are then the base's no-answer
message. In step 7 the reply that goes on after the decision still says that no hold was placed. Seen failing on
2026-12-28 by leaving `_from_earlier_call` out of `_base_withholds`
(`packages/ops_agent_kernel/src/ops_agent_kernel/kernel.py`).
