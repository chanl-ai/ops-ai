# The second line reads the risk portfolio, a project hub and a draft

Status: draft. Changed on purpose for the rule that Risk needs `access.manage` (the Risk row in `docs/architecture/roles-and-permissions.md`); not run since the change, only `node --check` and `make usecase-lint`. Id: `uc-991`. Service: `platform-service`. Layers: ui.

Short title: The second line reads the risk portfolio, a project hub and a draft

## Story

As a second-line risk reviewer who holds `access.manage`, I want to see risk across every project, open one project's hub
and read a drafted assessment with its sources, so that I know where to spend review time this week. A colleague who
does not hold `access.manage` is told the pages do not exist, as when the area is off.

## People

| Person | Role | Does what |
|---|---|---|
| Priya Shah | admin in Operations (holds `access.manage`) | Reads the portfolio, a project's hub and a draft in the console |
| Ravi Menon | viewer in Operations | Opens the same pages and is told they lack access |
| James Richardson | builder in Operations (a member) | Opens the same pages and is told they lack access |

## In this example

In this example Priya opens AI Risk, reads the portfolio, opens the highest-risk project and one of its assessments'
drafts. Ravi and James then open the same three addresses and each page says they lack access. It assumes the install turns
`risk_area` on (`OPS_FLAGS`) and serves the fictional sample (`OPS_RISK_SOURCE=sample`,
`services/platform-service/seed/risk-sample.json`), so every answer is marked sample data.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | Priya walks from the sidebar to a draft and follows a citation to its passage | ui | 1-4 | 4 |
| S2 | Ravi, a viewer, and James, a builder, are offered no Risk row and are told on each page that they lack access | ui | 5-6 | 6 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The flag on | `OPS_FLAGS=risk_area` (the scripts set it) |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Priya opens AI Risk › Portfolio from the sidebar | The portfolio page opens |
| 2 | Priya reads the portfolio | Its numbers and projects, highest residual first, marked Sample data |
| 3 | Priya opens the first project from the projects table | Its hub, with its assessments |
| 4 | Priya opens an assessment's draft and clicks a citation | Risks with citations; the citation scrolls to its passage |
| 5 | Ravi and James open the sidebar, then the portfolio, the hub and the draft by address | No Portfolio row in the sidebar; each page shows the no-access page, naming Manage on Access, and none of the Risk page's content |
| 6 | Priya's pages and Ravi's no-access page are shot at 1440 and 390 | None scrolls sideways at 390 |

The flag and team rules have no use-case step: a use case's api layer runs on the shared stack or staging, whose
flags it cannot switch. `services/platform-service/tests/test_risk.py` proves them instead: with `risk_area` off every
route answers 404, with it on a person without `access.manage` gets 403 `admin_required`, an admin gets the model
marked sample, and a person acting in a team they are not in gets 403 `team_forbidden`.
`apps/console/src/lib/nav.test.ts` proves the sidebar and area tabs leave the area out while the flag is off or the
person lacks `access.manage`.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `platform-service/scripts/test-uc-991-ui.mjs` | Changed, not run: `node --check` only. The last green run read the pages as a viewer (2026-12-02, 8 checks); a viewer is no longer offered the Portfolio row, so the old step 1 would fail. Run `make usecase-test UC=uc-991 LAYER=ui` to see the new script green |

## Non-vacuous check

Step 1 fails when the sidebar row is gated off, since the walk starts from it; the script stood red at its first check
(the stub `make usecase-new` writes) before the pages existed. The flag check in `test_risk.py` failed with
`assert 200 == 404` when `area_on` in `risk_routes.py` was changed to never refuse. Step 5 fails when a page renders its
`risk-` content for Ravi or James, or when the sidebar still offers the Portfolio row.
