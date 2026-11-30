# A chat shows when its budget is spent and the person continues

Status: current. Id: `uc-108`. Service: `console`. Layers: ui, sdk.

Every chat conversation starts with its agent's per-conversation caps (model calls and cost; empty fields are the
platform defaults of 200 calls and 5.00, never unlimited). When a cap is reached, the next turn pauses and the chat
shows a card with what was spent, taken from the server's ledger. The conversation's owner continues it, which adds
one more allotment; whoever holds `chat.manage` in its team (Builder and Admin by default) can raise the caps for that conversation. The server checks who does which.
Design: [chat](../../console/chat.md).

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 and OPA :8181 | `make db-up` |
| James (builder), Priya (admin) and Maya on team_ops | platform-service dev seed |

The script starts the demo stack with platform sign-in, so turns run through models-service, which keeps the
conversation's budget, on the fake OpenAI. It creates an agent whose conversations may
make one model call.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James asks twice in his chat | The second turn shows the budget card "N of 1 model calls" matching the thread's ledger, with Continue and Raise (a builder holds `chat.manage`); the message box says the chat is paused |
| 2 | Maya, an approver, continues James's chat and raises it, both through the API | 403 each |
| 3 | James presses Continue | 200; the turn answers; the card says it was continued; the box takes messages again |
| 4 | Priya, an admin, asks twice in her own chat and raises the cap to 5 | 200; the card says "raised to 5" |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-108-ui.mjs` | passing |
| sdk | `console/scripts/test-uc-108-sdk.py` | step 3: the Python SDK's `chat.budget` reaches the budget route (the pause itself is proved on the ui layer) |

## Non-vacuous check

Step 2 runs the server's checks with the wrong people; `tests/api/test_chat_budget.py` covers the same with each role.
Removing `ensure_budget` from chat thread creation leaves the conversation without caps and step 1 finds no card.
