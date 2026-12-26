# A workflow started from chat outlasts the wait

Status: current. Id: `uc-workflows-3`. Service: `agents-service`. Layers: api, ui.

A person asks an agent to run a workflow, and the run takes longer than the 30 seconds the call waits for it. The reply
then ends with the run still going, and the chat shows the run's own state from then on: running, then succeeded or
failed.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | The reply ends soon, and the call shows a run still going, not a failure or a result | api | 1-3 | 2 |
| S2 | The run the chat named goes on and ends, and only one run was made | api | 4-5 | 4 |
| S3 | The chat card says running, also after a reload, then success once the run ends | ui | 6-8 | 8 |
| S4 | The card of a run that ended after the reply shows the run's own result | ui | 9 | 9 |
| S5 | On a phone the opened card keeps its parameters and result inside it | ui | 10 | 10 |
| S6 | The card of a run that ends without succeeding says failed | ui | 11-12 | 12 |
| S7 | The reply that started the run draws its plan once, and that plan's step stops being worked once the run ends | ui | 13-15 | 13 |
| S8 | The card names the run's state in words, shows no result before the run has one, and keeps the last state it read when a read fails | ui | 16-18 | 18 |
| S9 | A run that stops at a review says it waits for a person, links that person to its task, and the agent does not call it finished | ui | 19-21 | 21 |
| S10 | A reader who may not open the run is told so, and the plan does not draw its step as being worked | ui | 22 | 22 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The run | `make usecase-test UC=uc-workflows-3 LAYER=api` (or `ui`) |

The stack is the demo's on the fake model, on a database the run owns and removes. `ag_advisor` holds the seeded
`customer_summary` workflow. No workflow runner worker runs while the agent replies, so the run stays queued for as
long as the case needs.

Steps 19 to 21 run a worker and use a second agent. The script makes a workflow with one review step, "Purchase
request", and an agent that holds it, and publishes both through the API as James. Its own rules for the fake model sit
ahead of the demo's: asked "Is it done?", the model answers from the line about the run in its system prompt (a rule's
`told` pattern in `services/models-service/scripts/fake_openai`) and quotes the start of that line after "I was told".

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Ask `ag_advisor` to run the customer summary workflow | The reply ends within a minute; the call is not recorded as failed |
| 2 | Read the call | The run id and the status `queued`, with no result and no error |
| 3 | Read the reply's stream | It finishes without an error |
| 4 | Start a worker and read the run until it ends | `succeeded`, with the customer's summary |
| 5 | Count the workflow's runs | One more than before the question |
| 6 | In the console, ask the same question | The workflow's card says running and links the run |
| 7 | Reload the conversation | The card still says running |
| 8 | Start a worker and stay on the page | The card says success |
| 9 | Open the card | The customer's summary, as the run read returns it |
| 10 | Make the window 390 wide with the card open | The Parameters and Result blocks end inside the card, the card inside the window, and the page does not scroll sideways |
| 11 | Stop the worker and ask in a new conversation | The card says running |
| 12 | Cancel that run and stay on the page | The card says failed |
| 13 | At step 8, read the plan of the reply | One plan card, the stored steps, with no plan card of the turn beside it; no step spins, and the steps read "1 of 1 done" |
| 14 | After step 10, reload the first conversation and read the plan again | The same as step 13 |
| 15 | After step 12, read the plan of the cancelled run's reply | One plan card; no step spins, the step's icon reads Failed, and the steps read "0 of 1 done" |
| 16 | Read the card's badge at steps 6, 8 and 12 | Queued, then Finished; Cancelled for the cancelled run |
| 17 | At step 6, open the card | The Parameters block and no Result block |
| 18 | At step 11, drop the browser's connection for the reads of that run, then restore it | The card still says running, with Queued and its link to the run, and its line says the page could not check it again |
| 19 | With a worker running, ask the purchasing agent to send a purchase request for a label printer | The card's badge reads "Waiting for a person", and its line links "Open in Human Tasks" |
| 20 | Follow the link, with another purchase request waiting from before and one from after | Human Tasks opens with this run's task: its id in the address, its question, and its link to the run |
| 21 | Go back to the chat and ask "Is it done?" | The model is not told that the run finished, and the reply says it is not done yet |
| 22 | After step 18, answer the reads of that run with a 403 and reload; then let the reads through and reload | The card says "You cannot open this run."; the plan's step has no spinner and its icon reads State unknown |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-workflows-3-api.py` | passing |
| ui | `agents-service/scripts/test-uc-workflows-3-ui.mjs` | written |

## Non-vacuous check

`2 the call carries the run id and the run's own status` and `8 the card says success once the run ends` fail when the
call records a run still going as failed, or when the card draws only what the call recorded. `9 the opened card shows
the result the run ended with` fails when the card has the run's state but not its output. `10 at 390 the opened card holds its parameters and result, and the page
does not scroll sideways` fails when a block of the card is drawn past the card's right edge, or the card past the
window's. `13 once the run ends the reply draws its plan once, with every step done and none being worked, without a reload`
fails when the plan draws the step's stored status and not the state of the run the step names, or when the turn's
plan card, which never changes after the plan is made, is drawn beside the stored steps; it is red until the reply
draws one plan that reads the run, as are 14 and 15. `16 the badge names the state of the run in words` fails when the badge shows the
call's state or the run's raw status. `17 the opened card of a run still going shows its parameters and no result` fails
when the card draws what the call recorded, the run's id and `queued`, as a result. `18 a card that cannot read its run
again keeps the last state and its link, and says it could not check again` fails when a failed read clears the card's
state, or leaves it looking current. `19 the card of a run that stops at a review says Waiting for a person and links
Human Tasks` fails when the card draws a paused run as running or drops the link. `20 the link opens the run's own task,
not only the list` fails when the link carries no task or another one: Human Tasks then opens the first of its queue, and
the three waiting requests differ in their question and run. `21 asked whether it is done while the run waits for a
person, the model is not told that the run finished and the reply does not say so` fails when the model's request says of
the waiting run that it finished: the reply then reads "Yes, it is done", with the words the model was given. It also
fails when the request says nothing of the run. It is red until the request tells a waiting run from a finished one.
`22 a plan step whose run the reader may not open is drawn at rest as State unknown, and the card says so` fails when a
refused run leaves its step being worked: in `stepsByRuns` (`apps/console/src/lib/chat-run.ts`), return the step as
stored when one of its runs may not be opened, and the step spins again.

## Not shown by this use case

| Behaviour of the card | Why no step shows it |
|---|---|
| The words for a run that is stuck, on a timer, waiting on runs it started or on an outside event | Neither workflow here has a step that waits for anything but a person |
| An open card reads its run less often over time, stops after an hour and says to reload | It takes an hour of an open page |
| A call that repeats the one that started the run draws no second card | The scripted reply makes the call once |
