# The second line reads the risk portfolio, a project hub and a draft

Status: passing on the box (2026-12-02, 16 checks, steps 1 to 14). Id: `uc-987`. Service: `platform-service`. Layers: ui.

Short title: The second line reads the risk portfolio, a project hub and a draft

## Story

As a second-line risk reviewer, I want to see risk across every project, open one project's hub and read a drafted
assessment with its sources, so that I know where to spend review time this week.

## People

| Person | Role | Does what |
|---|---|---|
| Rhea Menon | viewer in Operations | Reads the portfolio, a project's hub and a draft in the console |
| Priya Shah | admin in Operations | Reads the same three pages |

## In this example

In this example Rhea opens AI Risk, reads the portfolio, opens the highest-risk project and one of its assessments'
drafts. It assumes the install turns `risk_area` on (`OPS_FLAGS`) and serves the fictional sample
(`OPS_RISK_SOURCE=sample`, `services/platform-service/seed/risk-sample.json`), so every answer is marked sample data.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | Rhea walks from the sidebar to a draft and follows a citation to its passage | ui | 1-4 | 4 |
| S2 | Priya, an admin, reads the same pages without sideways scroll or page errors | ui | 6, 14 | 14 |
| S3 | Rhea, who only reads, sees the draft's actions locked | ui | 5 | 5 |
| S4 | Priya reads the overview over its range and switches what the heat map counts | ui | 7 | 7 |
| S5 | Priya asks the hub's risk knowledge and gets an answer that cites its passages | ui | 8 | 8 |
| S6 | Priya accepts, rewrites, regenerates and asks on a draft; nothing is kept on sample data | ui | 9 | 9 |
| S7 | A risk with no evidence goes to the business as a question and cannot be accepted | ui | 10 | 10 |
| S8 | A script with an API key cannot write to the risk area | ui | 11 | 11 |
| S9 | Nobody reads a project while acting in a team they are not in | ui | 12 | 12 |
| S10 | Maya, a reviewer, asks and accepts but cannot rewrite or regenerate | ui | 13 | 13 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The flag on | `OPS_FLAGS=risk_area` (the scripts set it) |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Open AI Risk › Portfolio from the sidebar | The portfolio page opens |
| 2 | Read the portfolio | Its numbers and projects, highest residual first, marked Sample data |
| 3 | Open the first project from the projects table | Its hub, with its assessments |
| 4 | Open an assessment's draft and click a citation | Risks with citations; the citation scrolls to its passage |
| 5 | Rhea looks at the draft's actions | Accept, Rewrite, Regenerate and Ask are locked, each with why |
| 6 | Priya opens the same three pages | Each renders at 1440 and 390 without scrolling sideways |
| 7 | Priya opens AI Risk › Overview and picks Above appetite | A 5x5 heat map whose counts change with the metric |
| 8 | Priya asks the hub: does a vendor that changes its model provider need a re-test? | An answer whose every [n] is a listed passage |
| 9 | Priya accepts the first risk, rewrites it, regenerates it, asks about the open question, then reloads | Each says Not saved on sample data; after the reload the risk reads as before and is not accepted |
| 10 | Priya opens the Atlas CRA draft and looks at r4, which has no evidence | No Accept; Send question fills the question box with "Is there evidence…" |
| 11 | A script posts an accept with an API key, as X-Api-Key and as a bearer | 401 `person_required` both times |
| 12 | An admin's session asks for the hub acting in a team she is not in | 403 `team_forbidden` |
| 13 | Maya, a reviewer, opens the Atlas CRA draft, accepts r1, asks, and her session posts a rewrite and a regenerate | Rewrite and Regenerate locked; the accept and the answer show; the rewrite and the regenerate each get 403 `role_required` |
| 14 | Every page above, at 390 and in the browser console | No page scrolls sideways and none logs an error |

The flag and team rules have no use-case step: a use case's api layer runs on the shared stack or staging, whose
flags it cannot switch. `services/platform-service/tests/test_risk.py` proves them instead: with `risk_area` off every
route answers 404, on each answers its model marked sample, and a person acting in a team they are not in gets 403
`team_forbidden`; each route's role cell (a Chat user cannot read, a Viewer cannot act, a Reviewer cannot rewrite), the
overview's range and metric limits, question and instruction lengths, and unknown questions and risks are there too.
`apps/console/src/lib/nav.test.ts` proves the sidebar and area tabs leave the area out while the
flag is off.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `platform-service/scripts/test-uc-987-ui.mjs` | steps 1 to 14 passing on the box (2026-12-02, 16 checks) |

## Non-vacuous check

Step 1 fails when the sidebar row is gated off, since the walk starts from it; the script stood red at its first check
(the stub `make usecase-new` writes) before the pages existed. The flag check in `test_risk.py` failed with
`assert 200 == 404` when `area_on` in `risk_routes.py` was changed to never refuse.
