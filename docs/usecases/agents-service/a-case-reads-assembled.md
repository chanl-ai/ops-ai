# A case reads assembled

Status: current. Id: `uc-251`. Service: `agents-service`. Layers: api, ui.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | James opens the case and reads its fields in the complaint type's order, the amount as money | ui | 1 | 1 |
| S2 | The case says what it waits on, links the task, and lists the drafted action as pending | ui | 2 | 2 |
| S3 | Maya follows that link and approves on the task page; the fee is waived, and the case then reads nothing left and the action approved | ui | 4 | 4 |
| S4 | The same through the API, with the case's run, workflow and file, and its decision in Activity | api | 0-5 | 5 |
| S5 | An admin, who may approve her own requests, still has to click before her own run's write is sent | api | 6-7 | 6 |

A fee dispute workflow, configuration in the script and nothing in code, opens a case of the seeded `complaint` case
type and waits on a person to approve waiving the fee. One call, `GET /v1/cases/{id}`, returns the case assembled for
its page: its typed fields in the case type's order, what it waits on and the drafted action, the run and workflow
that opened it, and the dispute letter the run was given. Approved on its own task page, the fee is waived,
and the case then reads the action approved and the decision in its activity. A real worker runs it; no model call is
made. James, a Builder, starts the run and may not decide its write; Priya, the team's Admin, may.

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL | `make db-up` |
| The run | `make usecase-test UC=uc-251 LAYER=api` |

The stack is agents-service, tools-service (the tool gateway) and platform-service (sign-in, and the team's approval
rules the gateway reads for every write) with a workflow worker, on the scripted model. All of them take
platform-service's sign-in: a gateway in another sign-in mode refuses every approved write.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 0 | Save and publish the fee dispute workflow | 201, the version goes live |
| 1 | Start it for Marcus Bell's late fee, with the dispute letter's file in the input; read the case | Fields in the `complaint` type's order: complaint, category, urgency (empty), amount `35.00`; `caseType` names `complaint` |
| 2 | The same read | One waiting task, the next action pointing at it, one drafted action `pending` linking the same task |
| 3 | The same read | `links.runs` holds the run, `workflow` names Fee dispute (uc-251), `links.files` holds dispute-letter.pdf |
| 3a | As James, who started the run, approve its task | 403 |
| 4a | As Priya, approve the task on its page (`POST /reviews/{id}/decision`) and wait for the run to end | The run succeeds with the outcome `waived`: the gateway ran the waive |
| 4 | Read the case again | Nothing waiting, no next action, the action `approved` |
| 5 | `GET /v1/activity?case={id}&kind=decision` | One decision; the case's feed tells its story |
| 6 | As Priya, who may approve her own requests, start a second run | It holds at its review; the fee is not waived |
| 7 | As Priya, approve that review | 200; only then the fee is waived and the run ends `waived` |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-251-api.py` | passing |
| ui | `agents-service/scripts/test-uc-251-ui.mjs` | passing: the case page as James reads it, the task as Maya decides it |

## Non-vacuous check

Step 4a fails when the approved write is not sent: with tools-service left on dev sign-in the waive ends "The acting-for
token is not valid: it is not signed by platform-service." and the run ends `failed`. Step 4 reads the case after it, so
it cannot pass on the moment before the write was refused.

Step 6 fails when a starter who may decide is approved without a click: the waive then runs with nobody asked. Step 7
is its pair, the same run waived once she clicks.

With `waiting_of` in `api/case_page.py` returning nothing, step 2 fails (no waiting task, no next action) and the
unit test `tests/api/test_case_page.py::test_the_case_says_what_it_waits_on_until_the_task_is_decided` fails with it.

## What this does not cover

Who may approve their own request and what happens when that right ends while a run waits: `uc-009`. How the gateway
binds `cardAccount` to the case is the tool's own check, covered by tools-service. The case page in the console is the
ui layer above.
