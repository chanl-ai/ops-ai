# See a failed job and try it again from one page

Status: current.

In this example a team member starts work that runs in the background, sees it on one page, finds the run that failed, tries it again and stops one that is still running. Another team sees none of it, and the workspace admin sees both teams in one list.

| Use case | |
|---|---|
| Id | `uc-1310` |
| Area | Knowledge |
| Runs | api, sdk (Python) and cli scripts; the console steps in their own script |
| Run it | `make usecase-test UC=uc-1310` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A member sees a sync, a reading and a workflow run with their names, team and starter, and sees them end | api | 1-2 | 2 |
| S2 | A run that failed says why in a sentence, with no text from the system that failed | api | 3 | 3 |
| S3 | The member tries it again and the same run finishes; a running one is stopped | api | 4-6 | 5 |
| S4 | Another team sees none of it; the admin sees both teams in one list | api | 7-8 | 8 |
| S5 | A service that does not answer is named and the rest is listed | api | 9 | 9 |
| S6 | The command line shows the same rows as the page | cli | 10 | 10 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, team A (Operations) | Builder | the seeded `j.richardson@harborpine.example` |
| Elena Marsh, team B (Card Services) | Builder | invited by the run |
| Wanjiru Kamau | Workspace admin | the seeded `w.kamau@harborpine.example` |

## Before you start

- The run starts platform-service, agents-service with one workflow worker, tools-service and kb-service (with files-service and documents-service), each signing people in. No model is called.
- Team A has a knowledge base `Fees` with the website source `Fees website`, whose site this machine serves, and the workflow `Refund` with one web request to a small server the run starts. That server answers at once, only when released, or with a 500, as each step tells it.
- The website plugin comes from the plugins checkout (`OPS_PLUGINS_REPO`, beside this repository when unset).

## Steps

| # | Do | Expected |
|---|---|---|
| 1 | As James, with the server holding its answer: start a run of `Refund`, ask for the reading of `packet.pdf` (40 pages) and sync `Fees website` | The run is listed waiting or running and the reading is listed, each with its name, team Operations and James's name. The sync is listed once it has ended |
| 2 | Let them end | Each is done; the finish time and time taken are filled; the reading shows 40 of 40 pages |
| 3 | Make the server answer 500 and run `Refund` again | The run is failed with a sentence; neither the list nor the job holds text of the reply |
| 4 | Make the server answer and try the failed job again | The web request is sent again and the same run is done; no second run is made |
| 5 | Start a run the server holds, and stop it | Cancelled; neither try again nor stop is offered |
| 6 | Read the failed count before step 3, after it and after step 4 | It goes up by one, then down by one |
| 7 | As Elena of team B | None of team A's jobs are listed; opening, trying again and stopping one answer 404 and change nothing |
| 8 | As the admin, team All | The jobs of both teams, newest first; page 2 repeats nothing from page 1 |
| 9 | Stop documents-service from answering and list again | The other jobs are listed and `unreachable` names documents, within the time limit for each service |
| 10 | `opsai jobs list --state failed` | The same rows as the page with that filter |

## What proves it

| Layer | Script | Covers |
|---|---|---|
| api | `scripts/test-uc-1310-api.py` | Steps 1 to 9 through `GET /v1/jobs` and its routes |
| sdk | `scripts/test-uc-1310-sdk.py` | Steps 1 to 8 through the Python SDK's `jobs`, with workflow runs |
| cli | `scripts/test-uc-1310-cli.py` | Steps 3, 4, 5, 7, 8 and 10 through `opsai jobs` |
| ui | `scripts/test-uc-1310-ui.mjs` | Steps 1 to 5 and 7 to 9 on the Jobs page, without the sync; no screen shows the count of step 6 |

The non-vacuous check is step 7: team B is refused a job that team A left failed and could try again, and the job stays failed with no request sent. It is paired with step 4, where the same call by team A sends the request.

## Gaps

| Product fix | What it is |
|---|---|
| Syncs while they run | A sync is listed only once it has ended, so step 1 does not see it waiting or running |
| Readings in the sdk and cli layers | Only the api and ui layers start a reading |
| TypeScript | The sdk layer drives the Python SDK only |
