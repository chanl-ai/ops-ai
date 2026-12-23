# A risk admin assesses a project and sets its level by hand

Status: draft. Id: `uc-1001`. Service: `platform-service`. Layers: api, sdk, cli, ui.

Short title: A risk admin assesses a project and sets its level by hand

## Story

As a second-line risk reviewer who holds `access.manage`, I want to answer five questions about a project and get its
risk level and the reviews it needs, so that every AI system the team runs has a level set the same way; and as the
team's admin I want to change that level with a reason the audit log keeps, for the case the questions do not fit.

## People

| Person | Role | Does what |
|---|---|---|
| Priya Shah | admin in Operations | Assesses the project, then sets its level by hand |
| James Richardson | builder in Operations (a member) | Is refused the assessment |

## In this example

In this example Priya adds a claims triage model that decides about one named person, reads personal data, is used
without a check, runs on a vendor's model and reaches up to 10,000 people: 11 points, Critical, with a privacy review
and a vendor review waiting. She then sets it to High because the pilot runs in one region. It assumes the stack
`make up` started with `risk_area` on and saved projects (`OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored`).

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A project not yet assessed reads as none, not as missing | api | 1-2 | 2 |
| S2 | Five answers give the points, the level and the reviews, and the level is the project's everywhere | api | 3-5 | 5 |
| S3 | An answer missing or out of range saves nothing | api | 6 | 6 |
| S4 | Only a team admin sets the level by hand, only with a reason, and the audit log keeps it | api | 7-9 | 9 |
| S5 | A member of the team without `access.manage` is refused | api | 10 | 10 |
| S6 | Through the SDK, five answers give the level, and a level set by hand reads back with its reason | sdk | 1-4 | 4 |
| S7 | Through the CLI, a missing answer sends nothing, five answers print the level, and the level is set by hand | cli | 1-4 | 4 |
| S9 | Through the CLI, `opsai risk projects send` refuses a project with no assessment, sends an assessed one to In review, and refuses a second send while one waits, each refusal exiting non-zero in the route's words | cli | 11-13 | 13 |
| S10 | The Portfolio and the project page count the questions waiting on the project team, and the sign-off time once a project is approved | api | 12-15 (api) | 15 (api) |
| S8 | On the Assessment tab, Save waits for every answer, five answers save as Critical, and the level is set by hand only with a reason | ui | 1-4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| Local | PostgreSQL :5477 (`make db-up`); the stack `make up OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored` started |
| Staging | Safe: each layer deletes the project it made |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Priya adds the claims triage model | 201; risk level not rated |
| 2 | Priya reads its assessment | 200 with no assessment (null) |
| 3 | Priya answers the five questions | 201; 11 points, Critical; a privacy and a vendor review, both waiting |
| 4 | Priya reads the assessment again | 200; the same answers; the project's level is Critical, from the assessment |
| 5 | Priya filters the AI inventory to Critical | The model is listed as Critical |
| 6 | Priya sends the answers with reach left out | 400 `validation_failed` naming `reach`; the saved assessment is unchanged |
| 7 | Priya sets the level to High with a blank reason | 400; the level stays Critical |
| 8 | Priya sets the level to High with a reason | 200; previous level Critical, now High, set by hand |
| 9 | Priya reads the audit log for the project | One `risk_project.risk_level_set` entry with Critical, High and the reason |
| 10 | James reads and answers the assessment | 403 each |
| 11 | Priya runs `opsai risk projects send` on the project before it is assessed | Exit not 0; `no_assessment:` and the route's sentence on stderr |
| 12 | Priya runs it again once the project is assessed | Exit 0; the project is printed `now in_review` |
| 13 | Priya runs it a third time | Exit not 0; `sign_off_waiting:` and the route's sentence |

The api layer numbers its own steps 12 to 15, which count the Portfolio and the project page:

| # | Step | Expected |
|---|---|---|
| 12 | Priya drafts the assessment and sends one question to the project team | The Portfolio reads one more open question; the project page reads 1 open and 1 waiting on the project |
| 13 | Priya answers the assessment again | The question ends: the project page reads 0 and 0, and the Portfolio is back to its count before step 12 |
| 14 | The Reviews queue's tool approves each waiting review, Priya asks for sign-off, and the tool approves it | Each decision 200; the Portfolio lists the project as approved |
| 15 | Priya reads the Portfolio | Days to sign-off is a whole number (a same-day approval reads 0) and is not listed as not tracked |

Each layer deletes the project it added at the end.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `platform-service/scripts/test-uc-1001-api.py` | passing |
| sdk | `platform-service/scripts/test-uc-1001-sdk.py` | passing |
| cli | `platform-service/scripts/test-uc-1001-cli.py` | passing |
| ui | `platform-service/scripts/test-uc-1001-ui.mjs` | passing |

## Non-vacuous check

Step 2 fails while the read starts from the intake instead of the project: before that fix it answered 404 for a project
never assessed, and the UI walk of the Assessment tab failed on that request (2026-12-15).

Steps 11 and 13 fail when the CLI exits 0 on a refused call: with `refuse` in `_cli/common.py` returning 0, the run
printed `FAIL 11 ... (0, '... no_assessment: Take the assessment before sending this project for sign-off.')` and the
same for `sign_off_waiting` (2026-12-22).
