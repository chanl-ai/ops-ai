# A failed run continues on the fixed workflow version

Status: current. Id: `uc-968`. Service: `agents-service`. Layers: api, ui.

Short title: A failed run continues on the fixed workflow version

## Story

As a builder, I want a run that failed on a workflow version I have since fixed to continue on the fixed version from
the step that failed, so that the item finishes without starting over and no write it already made is sent again.

## People

| Person | Role | Does what |
|---|---|---|
| A builder in Operations | Builder | Publishes both versions, starts the run and sends it on to the live version |

## In this example

In this example we will publish a refund workflow whose version 1 sends refunds over 100 to a Failed end. A refund of
250 fails. We will publish version 2 with the limit raised to 1,000, send the failed run on to the live version, and
check that it ends Approved on version 2, with the step before the change run once and the changed rule run again. It
runs against the stack `make up` started, with its own data deleted at the end. There is no model in this example.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A run that failed on a fixed version continues on the live version | api | 1, 2, 3 | 3 |
| S2 | Steps the fix did not change do not run again | api | 4 | 4 |
| S3 | On the failed run's page, Retry offers the live version and choosing it ends the run Approved | ui | 1, 2, 3 | 3 |

## Preconditions

| Needs | How |
|---|---|
| The local stack | `make up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Publish version 1 and start a refund of 250 | The run fails on version 1 |
| 2 | Publish version 2 with the limit raised to 1,000 | Version 2 is live |
| 3 | Retry the run from its failed step onto the live version (`POST /v1/runs/{id}/redrive` with `{"version": "live"}`) | 200; the run ends Approved on version 2 |
| 4 | Read the run's steps | The data step ran once; the changed rule ran twice, once on each version |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-968-api.py` | works |
| ui | `agents-service/scripts/test-uc-968-ui.mjs` | works |

## Non-vacuous check

Step 3. With the move onto the live version removed from the run's update (`**moved` in `RunStore.retry`,
`packages/ops_engine/src/ops_engine/store/runs.py`), the run stays on version 1 and fails again. In the ui script, with the live choice sending the pinned version, the badge stays Failed
and step 3 fails.

## Not covered

The refusals when no version is live or the live
version no longer has the failed step (`services/agents-service/tests/api/test_run_redrive.py`).
