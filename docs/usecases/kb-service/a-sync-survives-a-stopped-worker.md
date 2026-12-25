# A knowledge sync survives a stopped server

Status: draft. Id: `uc-kb-1`. Service: `kb-service`. Layers: api, ui.

Short title: A sync survives a stopped server

## Story

As a builder, I want a sync to finish after the server running it stops, so that I do not have to notice and ask again.

## People

| Person | Role | Does what |
|---|---|---|
| Maya | builder | Adds 20 policy files to a source |
| Ravi | viewer | Reads the source's Runs |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Maya creates a file source with 20 policy PDFs and Sync on create | A run is `running` |
| 2 | The kb-service process is killed, then started again | The same source's run ends `success`; nobody asks again |
| 3 | Maya opens the base's documents | 20 documents, each `indexed`, none twice |
| 4 | Read `/health/background` on kb-service and documents-service | `knowledge_jobs` and `document_jobs` listed once each |
| 5 | Walk (ui): Maya opens the source's Runs while a run waits | "Waiting for a worker" after a minute; behind a running one, "Queued: starts when the current run ends" |
| 6 | Walk (ui): the files service is down and the run is between tries | "Try 2 of 3 at 14:32: the file store did not answer", with the next try's time |
| 7 | Walk (ui): a run has failed for good | It shows the failed label and the reason |
| 8 | Walk (ui): Ravi opens the same Runs at 1440 and 390 wide | The same lines, nothing clipped, no control that starts or cancels a run |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| test | `services/kb-service/tests/test_durable_jobs.py` | a clean stop (`test_a_clean_stop_gives_the_job_back_and_the_next_server_finishes_it`) and a worker that goes quiet until its lease expires (`test_a_rebuild_whose_server_went_quiet_is_taken_over_and_finished_at_once`); a use case on the target cannot stop its server |
| api | `kb-service/scripts/test-uc-kb-1-api.py` | a sync run by the job runner, steps 3 and 4; not the restart, which only the test layer drives; passes on a local stack |
| ui | `kb-service/scripts/test-uc-kb-1-ui.mjs` | steps 5, 6 and 8 (5 and 6 with the run list answered in the browser); step 7 is TODO; steps 5 and 6 not yet run |

## Non-vacuous check

Step 2 fails while a run lives in the server's memory: after the restart it stays `running` until the stale sweep ends
it as failed.
