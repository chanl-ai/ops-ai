# A banker decides a drafted write inside the chat

Status: current. Id: `uc-072`. Service: `console`. Layers: ui.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL :5477 and OPA | `make db-up` |
| platform-service's dev seed | Priya Shah, an Admin of Operations; password `northfield-demo` |
| The scripted model | the ui harness's agents-service; the Wire Fraud Sentinel cites the People knowledge base and drafts wire holds |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Priya opens her thread with the Wire Fraud Sentinel and asks for the daily wire limit | the answer streams in; its citation opens on the passage |
| 2 | She asks for a 24-hour hold on wire W-88213 | an approval card in the thread names the wire, with Approve |
| 3 | She approves | no password is asked; one decision, accepted; the thread resumes with "The hold is in place." |
| 4 | She opens that review in Reviews | "Approved by" names her, as the API records it, and no step-up is shown |
| 5 | She asks for a hold on W-77001 and rejects it with a reason | the card keeps the reason; the agent says the wire continues |
| 6 | The agent asks her a question with a required text field and a required choice | the card asks one thing at a time and opens on "1 of 2" with nothing to press; Next comes with an answer and goes when the field is cleared; the second question cannot be sent before a choice; Send answer closes the card to one line |
| 7 | The agent asks her a question of two required choices; she picks one, goes Back and returns, picks the other, then sends | while the reply is still being written the first question shows greyed; one question shows at a time; focus moves to the next one's first choice; Back keeps the pick; nothing is sent before Send; a double press sends once; the card closes to one line and her message holds both answers, also after a reload. A second card answered in another window says it was already answered and closes |
| 8 | She types six lines, clears them, scrolls up, types again and sends | the newest line stays in view while the message box grows; reading above, she is left there; the sent message and its reply come into view |

Only an Admin may approve their own request (Approvals · decide), so an Admin asks and approves here. The Branch
Concierge's knowledge has no passage the scripted model cites, so the Wire Fraud Sentinel carries this flow. A tool or
the workspace can ask an approver to sign in again; both settings are off by default, and this tool's is off.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-072-ui.mjs` | steps 1-6 passing, each on its own branch; the joined script and steps 7 and 8 not run yet |

## Non-vacuous check

Step 3 fails if approving asks for a password: "Confirm it is you" opens and no decision is recorded.
Step 6 fails if a required question can be passed without an answer: the card opens with Next or Not sure to press.
Step 7 fails if the card is drawn as one form: the second question is there before the first pick, and there is no Back.
Step 8 fails when the list follows only its own growth: the newest line is under the message box, and a sent message stays out of view.
