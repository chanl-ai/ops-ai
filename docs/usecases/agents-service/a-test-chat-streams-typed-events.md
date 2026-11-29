# A test chat streams typed events and a turn can be stopped

Status: draft. Id: `uc-950`. Service: `agents-service`. Layers: api, sdk. Design id: uc-agents-5.

Short title: A test chat streams typed events and a turn can be stopped

## Story

As a developer reading a thread's stream, I want each event's data described in the API, and a way to stop a turn
that is still running, so that my reader knows what a plan looks like and a person can stop a reply they no longer
want.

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
| 6 | Her reply drops after its second frame; she picks it up from that frame's `seq` | Each later frame arrives once, in order, ending at `done` |
| Open | A turn held at a tool call is stopped and starts no further call | Covered by `services/agents-service/tests/engine/test_turn_stop.py`: no public route holds a scripted call open |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-950-api.py` | written |

## Non-vacuous check

Step 2 fails if the plan event's data is declared as an open object. Before the stream union was declared, step 1
failed with `declared: False`.
