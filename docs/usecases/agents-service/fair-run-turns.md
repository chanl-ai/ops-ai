# Fair run turns

Status: draft. Id: `uc-1012`. Service: `agents-service`. Layers: api.

Short title: Fair run turns

## Story

As a member of a team with a single run to start, I want it to begin while another team's large batch is still
working, so that one team's batch does not hold up everyone else's work.

## People

| Person | Role | Does what |
|---|---|---|
| Priya Shah | admin in Operations (team_ops) | Starts a batch of 200 customer look-ups, then single runs and chat replies beside it |
| Nadia Petrov | member of Security (team_security) | Starts one run while the batch is working |

## In this example

In this example we will start a 200-row batch in Operations, start one run in Security while the rows wait, keep
starting single runs in Operations for a minute, and then set Operations' cap to 1 and read how chat replies behave.
It assumes the worker runs 4 rows at once and that each row holds its place for two seconds (a test mock on the core
bank's `get_customer`).

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A team's single run starts while another team's batch waits | api | 1, 2 | 2 |
| S2 | A team's single runs keep starting while its own batch runs, and the batch keeps moving | api | 4 | 4 |
| S3 | Every batch row runs once and the batch finishes | api | 6 | 6 |
| S4 | A chat reply is not refused or held by the team's batch or runs | api | 7 | 7 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| A worker with 4 places | Started by the script (`OPS_ENGINE_CONCURRENCY` default) |
| A team cap of 1 for step 7 | `OPS_ENGINE_TEAM_CAP=1` on the agents service and the worker, set by the script |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 0 | `POST /v1/runs` in test mode on the slow workflow | The run takes the mock's two seconds |
| 1 | `POST /v1/workflows/{id}/batches` with 200 rows in test mode, as Operations | 202; 200 runs are waiting for a place |
| 2 | `POST /v1/runs` for Security's workflow while the rows wait | The run's first step starts within 5 seconds of the run being created (1.4 s with fair turns, 307 s on develop) |
| 4 | `POST /v1/runs` for Operations' slow workflow once every two seconds for 60 seconds | Each run's first step starts within 100 seconds (90th percentile; 27 s with fair turns, 352 s on develop), and the batch's `finished` rises by at least 10 over the minute |
| 6 | Wait for the batch to end | 200 finished, 0 failed, and no run beyond the 200 rows, the probe and the singles |
| 7 | With no cap, then with a cap of 1 filled by a batch, `POST /chat/threads/{id}/messages`; then a reply that starts a workflow | Every reply starts; the workflow started by a reply finishes instead of waiting for the place the reply holds |

Steps 3 and 5 are not part of this use case.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-1012-api.py` | written |

## Non-vacuous check

Step 2 is the check. On develop, Security's single run starts after every row queued ahead of it: 298 seconds in the
run that failed it (`FAIL 2 team B's single run reaches its first step within 10 s ...: 'seconds': 297.66`; the bound is now 5 s). The same
run showed step 7 refusing a reply with `team_at_capacity` and a reply's workflow still queued after 90 seconds. On
the build with fair turns the run starts at the next free place.
