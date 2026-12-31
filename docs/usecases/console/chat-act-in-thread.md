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
| 6 | The agent asks her a question with a required text field and a required choice | the card opens with no field named as missing and the button's hint says what is needed; clearing the text field with the cursor still in it names nothing; leaving it names "Branch is required."; closing the choice without picking names "Day is required." |
| 7 | The agent asks her a question of two required choices; she picks one, types her own words for the other, goes Back and returns, then sends | while the reply is still being written the first question shows greyed; one question shows at a time; focus moves to the next one's first choice; Back keeps the pick and the words; nothing is sent before Send; a double press sends once; the answered card lists each question with its answer, also after a reload. A second card answered in another window says it was already answered and shows the answer kept. A page reloaded before Send starts again at the first question |

Only an Admin may approve their own request (Approvals · decide), so an Admin asks and approves here. The Branch
Concierge's knowledge has no passage the scripted model cites, so the Wire Fraud Sentinel carries this flow. A tool or
the workspace can ask an approver to sign in again; both settings are off by default, and this tool's is off.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-072-ui.mjs` | steps 1-6 passing; step 7 not run yet (its presses were walked by a separate script on a development copy) |

## Non-vacuous check

Step 3 fails if approving asks for a password: "Confirm it is you" opens and no decision is recorded.
Step 6 fails if a required field is named as missing before it is left: the question card opens with "Branch is required."
and "Day is required." showing.
Step 7 fails if the card is drawn as one form: there is no "Something else" button and no Back.
