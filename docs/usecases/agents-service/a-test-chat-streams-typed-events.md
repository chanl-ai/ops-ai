# A test chat streams typed events and a turn can be stopped

Status: current. Id: `uc-959`. Service: `agents-service`. Layers: api, sdk, ui. Design id: uc-agents-5.

Short title: A test chat streams typed events and a turn can be stopped

## Story

As a developer reading a thread's stream, I want each event's data described in the API, and a way to stop a turn
that is still running, so that my reader knows what a plan looks like and a person can stop a reply they no longer
want. As a person waiting on a long reply, I want it to finish in front of me after I reload the page or come back to
it, so that I do not ask again.

## People

| Person | Role | Does what |
|---|---|---|
| Maya Okafor | Branch member | Asks the fraud assistant to hold a wire, then chats |
| Nadia Petrov | Branch member | Tries to stop a turn in Maya's chat |

## In this example

In this example Maya asks the fraud assistant to hold wire W-48213. The automatic loop plans before any write, so
the stream carries a plan event, which is checked against the schema in the agents API description. It assumes the
scripted model and the seeded fraud assistant (`ag_fraud`).

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A developer reads a plan event that matches the schema the API describes | api | 1-2 | 2 |
| S2 | A person cannot stop a turn that already ended | api | 3 | 3 |
| S3 | A teammate cannot stop a turn in a chat they cannot read | api | 4 | 4 |
| S4 | A chat screen knows which run to stop from the turn's first frame | api | 5 | 5 |
| S5 | A person sees the turn's plan, each step with its state, after a reload too | ui | 6 | 6 |
| S6 | A person opens the steps of a helper the agent asked | ui | 7 | 7 |
| S7 | A person sees where the conversation was handed to another agent, and whose reply follows | ui | 8 | 8 |
| S8 | A person stops a running turn: one cancel, the reply stopped, no tool step after it | ui | 9 | 9 |
| S9 | A person reloads during a slow reply and sees the same reply finish | ui | 11 | 11 |
| S10 | A person stops a reply after reloading the page | ui | 12 | 12 |
| S11 | A person leaves chat during a reply, comes back, and sees it finish | ui | 13 | 13 |
| S12 | A person's Stop on a reloaded page still stops the reply when the server refuses the first cancel | ui | 14 | 14 |
| S13 | A person with the conversation open in two tabs sees the reply finish in both | ui | 18 | 18 |
| S14 | A person who reloads after pressing Stop sees the reply is stopping | ui | 20 | 20 |
| S15 | A person whose connection drops during the reply they asked for sees it finish once the connection is back | ui | 23 | 23 |
| S16 | A person whose reply was cut off by a service restart can use the chat again | ui | 27 | 27 |
| S17 | A person whose next message is refused at once keeps its text and can send it again | ui | 33 | 33 |
| S18 | A person sees that a step waits for approval, and which team approves | ui | 40 | 40 |
| S19 | A person sees the plan go on once the change is approved | ui | 41 | 41 |
| S20 | A person is not told a team that does not decide | ui | 42 | 42 |
| S21 | A person sees that a change was refused, and nothing read as done | ui | 43 | 43 |
| S22 | A person sees that a step waits for their own answer, and that it goes on once they give it | ui | 44 | 44 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

Steps 6 to 9 follow one another; steps 11 to 44 have a window each and go on side by side; step 27 kills the service, so
it comes last. The numbers left out are the rare faults of a connection, which `uc-1330` holds
([a chat reply survives rare connection faults](a-chat-reply-survives-rare-connection-faults.md)).

| # | Step | Expected |
|---|---|---|
| 1 | Maya starts a thread on `agent:ag_fraud` and streams "Hold wire W-48213 please" through `POST /v1/threads/{id}/runs/stream` | A `plan` event whose envelope matches the `plan` member of the stream's declared union in `openapi.json`; `seq` counts 0, 1, 2 and so on |
| 2 | The same plan event with its `steps` removed is checked against that member | Refused: the schema requires the steps |
| 3 | Maya posts `POST /v1/threads/{id}/runs/{runId}/cancel` on the run, which stopped for a review | 409 `run_finished` |
| 4 | Nadia posts the same cancel | 404: she cannot read Maya's thread |
| 5 | Maya sends "Hello" in a chat | The `start` frame carries `runId` |
| 6 | Maya opens a chat on the fraud assistant in the console and sends "Hold wire W-48213 please", then reloads | The reply shows the plan, each step with its state (Done, In progress, Not started, Waiting), before and after the reload; the held step is Waiting, never Failed |
| 7 | Maya sends a message that makes the team's default agent ask the disputes agent, then follows "See Card Dispute Resolver's steps" | The helper block links to `/chat/{thread}/runs/{run}`, and that page shows the helper's run. A reader who may not view the helper sees why instead; its trace answers 404 (`test_team_default_agent.py`, helper steps test) |
| 8 | The branch agent becomes a swarm that may hand to the disputes agent; Maya sends a hand-over | A divider reads "Handed over to Card Dispute Resolver · it answers from here", and the reply after it is credited to that agent |
| 9 | Maya sends a wire hold whose model call is held 8 seconds ("(hold 8 seconds)" in the message holds the scripted model), and presses Stop twice | Within a second of the first press the button reads "Stopping…" and is disabled; one `POST /v1/threads/{id}/runs/{runId}/cancel`; the reply reads "Stopped." and is stored with `stopped: true` and no tool call |
| 10 | Her reply drops after its second frame; she picks it up from that frame's `seq` | Each later frame arrives once, in order, ending at `done` |
| 11 | Maya asks "What can you help me with?" with the model call held 20 seconds, and reloads the page while it runs | "Still working" shows; then the reply's text arrives once and "Still working" goes, with no further reload, no error and one message sent |
| 12 | Maya asks for the wire hold again with the model call held 20 seconds, reloads, and presses Stop | One `POST /v1/threads/{id}/runs/{runId}/cancel`; once the held call returns, the reply reads "Stopped." and is stored with `stopped: true` |
| 13 | Maya asks again with a 20 second hold, opens My connections from the sidebar, and goes back | "Still working" shows; then the reply's text arrives once, with one message sent |
| 14 | Maya asks for the wire hold again with the model call held 20 seconds, reloads, and presses Stop; the browser answers the first cancel with 409 `run_finished`, as the service does when the run named is no longer the one writing the reply, and lets later ones through | The button still reads "Stopping…" after the refusal; a second `POST /v1/threads/{id}/runs/{runId}/cancel` goes out for the run the conversation names as running; the reply reads "Stopped." and is stored with `stopped: true` |
| 18 | Maya asks, then asks again with a 30 second hold; while it runs she opens the conversation in a second tab, and in the first tab rates the earlier answer "Good answer", which reads the conversation again | The second tab shows "Still working", sends one follow from `after=0` and no `POST` to a run; the first tab sends no follow though the conversation it read names the reply as running; both tabs show the reply's text once per answer, with no error; two messages sent |
| 20 | Maya asks for the wire hold again with the model call held 30 seconds, reloads, presses Stop, and reloads again while the held model call keeps the reply running | The cancel answers 200 and the conversation names the reply `running` and `stopping`. After the reload the line beside the button reads "Stopping…" and the button is disabled, with the reply still running; no second cancel in the next 3 seconds; the reply reads "Stopped." and is stored with `stopped: true` |
| 23 | Maya asks again with a 45 second hold; while the reply runs its connection is cut and the browser goes offline, and it comes back four seconds after the page noticed; then the same again for nine seconds under the joined reply | Offline, the page reads "The connection is lost. Waiting for it to come back…" with no Retry; once back, one read of the conversation, then "Still working"; the second time "Connection lost" stands beside Stop, nothing says the answer stopped, and "Still working" returns; the reply's text arrives once; the question shows once and one message was sent |
| 27 | Maya asks again with a 60 second hold; the agents service is killed while the reply runs and started again 20 seconds later, past the reply's 15 second lease, with no worker to take the reply over. She reloads the page and sends another question | The page reads "The reply stopped before anything of it was written. Send it again." with Retry, the question shows once, and there is no "Still working" and no Stop, before or after the reload; the conversation names no reply as running; the next question is answered. A stop asked of the dead reply answers 200 `stopping`, kept for a run that recovers it, and 409 `run_finished` once the next question was sent |
| 33 | Maya sends another question as soon as a reply has ended; the browser holds back the page's read of the conversation and refuses the question with 429 | "Too many messages. Wait a moment." with Retry, which stay once the read is answered; Retry sends the question |
| 40 | An agent that may write a customer note is made; Maya asks it for one, and reloads while it waits. At 1440 and at 390 wide, as steps 41 to 44 | The step is Waiting and ends "waiting for Operations to approve", before and after the reload |
| 41 | Priya approves the note, and Maya reloads | That step is Done and ends "approved"; the next reply's plan has every step Done |
| 42 | Maya asks the fraud assistant to hold the wire, and reloads; the hold's own template names Fraud Operations, while Operations decides | The card reads "Waiting on Operations"; the step is Waiting and ends "waiting for Operations to approve", before and after the reload |
| 43 | Priya refuses the hold, and Maya reloads | The step is Failed and ends "not approved" in both replies, and no step of the second is Done |
| 44 | The agent plans a visit and asks which day; Maya reloads and answers "Thursday" in the message box | The step is Waiting and ends "waiting for you", before and after the reload; then it is Done and ends "continued in the next reply", whose plan has every step Done |
| Open | A message sent while a rejoined reply runs keeps its own turn | No step: the composer offers only Stop while a reply runs, so nothing can be sent from the screen then |
| Open | A turn held at a tool call is stopped and starts no further call | Covered by `services/agents-service/tests/engine/test_turn_stop.py`: no public route holds a scripted call open |
| Open | The question of step 44 is answered with Send answer on its card | No step: both widths type the answer in the message box |
| Open | A step asks for a sign-in and holds a call for approval in the same reply | No step: the step names the approval only, and is Done once it is given |
| Open | A step asks for a sign-in and a question to the person in the same reply | No step: the step is kept as waiting for the answer, so a later read can finish it though nobody signed in |
| Open | A call fails beside one that works, and the reply then answers | No step: the next step is Done, even when the call that failed was made for it |
| Open | After a step asked for a sign-in, the same reply reads another app | No step: that read finishes the step, though nobody signed in |
| Open | Two plans of one chat have a step of the same title | No step: an earlier step that waits for a sign-in is matched by its title, so it reads Done once the later one is |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-959-api.py` | written |
| ui | `agents-service/scripts/test-uc-959-ui.mjs` | written |

## Non-vacuous check

Step 2 fails if the plan event's data is declared as an open object. Before the stream union was declared, step 1
failed with `declared: False`. Step 9 fails while Stop only closes the browser's stream: no cancel is sent, and the
server goes on to the tool call. Steps 11 to 13 fail while the page rejoins a reply only after a dropped connection:
the reloaded page shows no "Still working" and the reply appears only after another reload. Step 14 fails while the
page reads every 409 on a cancel as "the reply ended": one cancel is sent, "Stopping…" goes and the reply runs to its
end unstopped.

Steps 18 and 20 prove behaviour built before them; each was seen red once with the line it names broken on purpose.
Step 18 fails while a page follows a reply it is already streaming: the first tab sends a follow after it reads the
conversation. Step 20 fails while the page ignores `stopping` on the reply it joins: the line reads "Still working" and
Stop can be pressed.

Steps 23, 27 and 33 failed before their fixes. In step 23 the page offered Retry as soon as its stream broke and never
looked at the conversation again; with that alone fixed, the second loss ended in "The answer stopped part-way". In step
27 the dead reply read as running for good, so the page offered only Stop. In step 33 the refused question and its Retry
went.

Steps 6 and 40 to 44 failed before the waiting state. In steps 6, 40 and 42 the step was Failed and said "waiting for
your approval", whoever decided; in steps 41 and 43 the first reply's card said so for good; in step 44 the step read In
progress, with no word that the agent was waiting.
