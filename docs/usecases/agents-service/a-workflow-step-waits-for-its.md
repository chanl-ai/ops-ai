# A workflow step waits for its plan to be approved

Status: current. Id: `uc-964`. Service: `agents-service`. Layers: api, ui.

Short title: A workflow step waits for its plan to be approved

## Story

As a team reviewer, I want a workflow's agent step to wait for me when its agent's builder turned plan review on, so
that the plan is checked by a person even when nobody is watching the run.

## People

| Person | Role | Does what |
|---|---|---|
| James Carter | builder in Operations | Turns plan review on, runs the workflow, reads the waiting run and its plan |
| Maya Okafor | reviewer in Operations | Decides the plan: the person who started a run may not decide their own request unless they are an Admin (`own_request`, `packages/ops_access/src/ops_access/check.py`) |
| Nadia Petrov | reviewer in Security | Tries to decide a review of another team's run |

## In this example

In this example a card-disputes desk drafts its replies in a workflow. The agent plans first, and its builder wants
each plan approved before the agent goes on. It assumes the team's publish review is off, so a publish goes live at once.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | The run waits at the agent step, with the plan in Human Tasks | api | 1-3 | 2 |
| S2 | Only a reviewer of the run's team decides it | api | 4 | 4 |
| S3 | Approved, the step goes on with the plan kept | api | 5 | 5 |
| S4 | Rejected, the step takes its error port with the reason | api | 6-7 | 6 |
| S5 | James reads the waiting run and is offered no decision on it; Maya reads its plan, approves it at 1440, and the run goes on | ui | 2-5 | 5 |
| S6 | A rejected plan shows its reason on the run page at 390 | ui | 6 | 6 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL | `make db-up` |
| The run | `make usecase-test UC=uc-964 LAYER=api` |

platform-service, models-service on the fake OpenAI (`ai-steps-fake-openai` rules), agents-service and a workflow
worker, each on its own database. The fake model plans on `UC955-PLAN` while the plan tool is offered and answers in
words once the plan is kept. No real model is called.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James saves the agent's loop as plan and execute with plan review on, and publishes it | The spec saves; the version is live |
| 2 | He runs a workflow whose agent step asks the agent to draft a reply | The run waits at the step; its review lists the plan's title and steps |
| 3 | He reads the review | It holds the plan only, never the model's messages |
| 4 | Nadia, a reviewer in Security, approves it | Refused (403 or 404): the run belongs to Operations |
| 5 | Maya, a reviewer in Operations, approves it (in the api script the dev caller, who holds every cell) | The step goes on with the plan kept, answers, and the run ends done |
| 6 | James runs it again and Maya rejects the plan with a reason | The step takes its error port with that reason; the run ends failed |
| 7 | He reads both steps | Each ran one attempt; the plan was never retried |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-964-api.py` | passing, 7 checks |
| ui | `agents-service/scripts/test-uc-964-ui.mjs` | draft: the run page waiting, the plan in Human Tasks decided at 1440, a rejection at 390 |

## Non-vacuous check

Step 2 fails while the agent step runs with the default loop: with `loop=` taken out of the step's turn the script
stopped after step 1, the run never waiting, and step 5 fails while the resumed pass asks the model to plan again instead of carrying the approved plan.
The engine's own tests (`packages/ops_engine/tests/test_compiler.py`, the plan review pair) were seen red before the
change: no interrupt, and no recorded failure after an outage.
