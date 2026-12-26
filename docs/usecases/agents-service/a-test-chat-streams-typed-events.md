# A test chat streams typed events and a turn can be stopped

Status: draft. Id: `uc-959`. Service: `agents-service`. Layers: api, sdk, ui. Design id: uc-agents-5.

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
| S13 | A person who leaves chat while the page is between two connections of a reply leaves no connection behind | ui | 15 | 15 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Maya starts a thread on `agent:ag_fraud` and streams "Hold wire W-48213 please" through `POST /v1/threads/{id}/runs/stream` | A `plan` event whose envelope matches the `plan` member of the stream's declared union in `openapi.json`; `seq` counts 0, 1, 2 and so on |
| 2 | The same plan event with its `steps` removed is checked against that member | Refused: the schema requires the steps |
| 3 | Maya posts `POST /v1/threads/{id}/runs/{runId}/cancel` on the run, which stopped for a review | 409 `run_finished` |
| 4 | Nadia posts the same cancel | 404: she cannot read Maya's thread |
| 5 | Maya sends "Hello" in a chat | The `start` frame carries `runId` |
| 6 | Maya opens a chat on the fraud assistant in the console and sends "Hold wire W-48213 please", then reloads | The reply shows the plan, each step with its state (Done, In progress, Not started), before and after the reload |
| 7 | Maya sends a message that makes the team's default agent ask the disputes agent, then follows "See Card Dispute Resolver's steps" | The helper block links to `/chat/{thread}/runs/{run}`, and that page shows the helper's run. A reader who may not view the helper sees why instead; its trace answers 404 (`test_team_default_agent.py`, helper steps test) |
| 8 | The branch agent becomes a swarm that may hand to the disputes agent; Maya sends a hand-over | A divider reads "Handed over to Card Dispute Resolver · it answers from here", and the reply after it is credited to that agent |
| 9 | Maya sends a wire hold whose model call is held 8 seconds ("(hold 8 seconds)" in the message holds the scripted model), and presses Stop twice | Within a second of the first press the button reads "Stopping…" and is disabled; one `POST /v1/threads/{id}/runs/{runId}/cancel`; the reply reads "Stopped." and is stored with `stopped: true` and no tool call |
| 10 | Her reply drops after its second frame; she picks it up from that frame's `seq` | Each later frame arrives once, in order, ending at `done` |
| 11 | Maya asks "What can you help me with?" with the model call held 30 seconds, and reloads the page while it runs | "Still working" shows; then the reply's text arrives once and "Still working" goes, with no further reload, no error and one message sent |
| 12 | Maya asks again with a 60 second hold, reloads, and presses Stop | One `POST /v1/threads/{id}/runs/{runId}/cancel`; the reply reads "Stopped." and is stored with `stopped: true` |
| 13 | Maya asks again with a 30 second hold, opens My connections from the sidebar, and goes back | "Still working" shows; then the reply's text arrives once, with one message sent |
| 14 | Maya asks again with a 60 second hold, reloads, and presses Stop; the browser answers the first cancel with 409 `run_finished`, as the service does when the run named is no longer the one writing the reply, and lets later ones through | The button still reads "Stopping…" after the refusal; a second `POST /v1/threads/{id}/runs/{runId}/cancel` goes out for the run the conversation names as running; the reply reads "Stopped." and is stored with `stopped: true` |
| 15 | Maya asks twice more with a 60 second hold and reloads each time; the browser answers the follow (`GET /v1/threads/{id}/runs/{runId}/events?after=N&follow=true`) with a stream that closes with no frame. The first time the conversation read that comes next is held, she opens My connections from the sidebar, and the read is then answered. The second time the read is answered at once and she opens My connections within the one second pause after it, with later follows left unanswered | No follow request in the 5 seconds after the held read is answered; no follow left open after she leaves during the pause (one the page opened before she left is closed by her leaving). Each reply is still running when checked |
| Open | A turn held at a tool call is stopped and starts no further call | Covered by `services/agents-service/tests/engine/test_turn_stop.py`: no public route holds a scripted call open |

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
end unstopped. Step 15 fails while the page does not look, after the conversation read and after the pause, whether
the person left: a follow request comes about a second after the held read is answered, and the one opened as she
leaves during the pause stays open.
