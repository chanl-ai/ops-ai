# See how far a sync is, what failed and try it again

Status: draft. Id: `uc-1400`. Service: `kb-service`. Layers: api, ui.

Short title: See how far a sync is, what failed and try it again

## Story

As a person who looks after a source, I want its page to say what is running, how far it is, which files failed and
why, with one button to try those files again, so that I never open a log to learn whether my documents arrived. As a
person who may only read, I want to see the same progress without a button I am not allowed to use.

## People

| Person | Role | Does what |
|---|---|---|
| James | builder | Adds two files, syncs, reads the failure and tries again |
| Ravi | viewer | Reads the same progress; the service refuses his Try again |
| Sade | admin of another team | Sees nothing of the source |

## In this example

A files source holds `fees.md` and `broken.pdf`, a PDF that asks for a password and cannot be read. No model is called.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | The newest run says one file failed and names it | api | 1, 2 | 2 |
| S2 | The run names each failed file with a reason, and the source counts them | api | 3 | 3 |
| S3 | A viewer sees the progress, is told they may not change the source, and Try again is refused (checks 4a and 4b) | api | 4 | 4 |
| S4 | Another team's person sees no run and cannot try again | api | 5 | 5 |
| S5 | Try again queues a run that reads only the failed file (checks 6a and 6b) | api | 6 | 6 |
| S6 | The Sync panel draws each state and shows Try again only to a person who may change the source (not run) | ui | 7-9 | 9 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| platform-service, kb-service, files-service, documents-service | the harness's `platform()` and `kb()` with sign-in |

Run: `make usecase-test UC=uc-1400 LAYER=api`.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Create a files source with the two files | No run and no failed file yet |
| 2 | Sync now | The newest run is that sync; it counts one failed file and names `broken.pdf` |
| 3 | Read that run's errors and the source | The run names `broken.pdf` with a reason; the source counts one failed and one ready |
| 4 | As a viewer, read the source, then ask to try again | The same run and file; `canEdit` is false; the request is refused with 403 and no run starts |
| 5 | As another team's person, read the runs and ask to try again | Refused |
| 6 | As the builder, Try again | A new run, the newest, started as a retry; `fees.md` is left unchanged, `broken.pdf` fails again by name, and the counts stay one failed and one ready |
| 7 | Open the source's page as the builder | The Sync panel names `broken.pdf` with its reason and offers Try again |
| 8 | Press Try again | The panel shows the run in progress, then the failure again |
| 9 | Open the page as the viewer, at 1440 and 390 | The same panel without Try again |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1400-api.py` | written; steps 1 to 6 |
| ui | `kb-service/scripts/test-uc-1400-ui.mjs` | written, not run: steps 7 to 9 |

## Non-vacuous check

Step 4b fails when the viewer's request is sent as the builder (a run starts). Step 6b fails when Try again is sent
without `retry` (a manual run, not a retry). The panel's states are held by the console's `sync-progress.test.ts`.
