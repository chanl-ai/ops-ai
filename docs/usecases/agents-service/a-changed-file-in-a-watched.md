# A changed file in a watched folder starts a workflow run

Status: draft. Id: `uc-1010`. Service: `agents-service`. Layers: api.

Short title: A changed file in a watched folder starts a workflow run

## Story

As a builder, I want a workflow to start for each new or changed file in a watched folder so that files dropped in
SharePoint are read without anyone uploading them.

## People

| Person | Role | Does what |
|---|---|---|
| Priya Shah | Admin | Connects SharePoint for the team |
| James Richardson | Builder | Watches the Policies Library, puts a workflow live on it and presses Check now |

## In this example

In this example James watches a SharePoint library and puts live a workflow whose first step is **Files changed**.
Each check's new files start one run each, as rows of a batch; a file too large to bring in is listed and starts
nothing. It assumes the built-in SharePoint plugin, served against its fake, and no model calls.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | James checks the folder and a run starts for each new file, listed on the workflow's Batches | api | 1-5 | 5 |
| S2 | A file added later starts one more run, and the files already read start none | api | 6 | 6 |
| S3 | Stop watching is refused while the workflow starts from the folder | api | 7 | 7 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The plugins checkout with the SharePoint fake | `OPS_PLUGINS_REPO`, as uc-779 |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Priya connects SharePoint for team_ops | The connection is made |
| 2 | James watches the Policies Library | 201, the watch |
| 3 | A workflow with a Files changed trigger on that watch is saved and published | Live |
| 4 | James presses Check now | The check ends with the library's files brought in |
| 5 | The workflow's Batches | Within seconds, one check batch: a run started for each of the three new files, the 30 MB file listed as too large with no run |
| 6 | A 20 MB file is added and James checks again | A second batch with that one file, its run started |
| 7 | James presses Stop watching | 409, naming the workflow |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `agents-service/scripts/test-uc-1010-api.py` | passing, 7 of 7 |

## Non-vacuous check

Step 5. With the collector not started in the workflow worker (`ops_agents/api/worker.py`, `collect_files_forever`),
no batch appears and step 5 fails with an empty batch list; seen red on 2026-12-20, then green with it started.
