# A source moved to another collection is found by a condition on it

Status: draft.

| Use case | |
|---|---|
| Id | `uc-1223` |
| Area | Knowledge |
| Service | `kb-service` |
| Layers | api |
| Run it | `make usecase-test UC=uc-1223 LAYER=api` |

Short title: A source moved to another collection is found by a condition on it

## Story

As a builder at an insurer, I want the passages of a source I move to another collection to be found under the new
collection, so that a search narrowed to underwriting includes the handbook that now belongs to it.

## People

| Person | Role | Does what |
|---|---|---|
| The builder account | builder | Pushes a handbook, moves its source to another collection and sensitivity, searches with a condition |

## In this example

In this example we will push a claims handbook into a source of the claims collection, move the source to
underwriting and mark it confidential, and search with a condition on each detail before and after. It assumes a local stack. Everything the run makes carries the run's own prefix and is deleted at the end.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A condition on the source's collection finds its passage | api | 1 | 1 |
| S2 | After the source moves, the passage is found under the new collection and not the old one | api | 2-3 | 2 |
| S3 | After its sensitivity changes, the passage is found under the new one only | api | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| A stack with the knowledge service | `make up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Push a handbook into a source of collection claims and search with the condition department is claims | The handbook's passage is found |
| 2 | Change the source's collection to underwriting and search with department is underwriting | The passage is found, with nothing pushed or split again |
| 3 | Search with department is claims | Nothing is found |
| 4 | Change the sensitivity to confidential and search with each sensitivity | Found under confidential, not under internal |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1223-api.py` | written |

## Non-vacuous check

Step 2 fails before the fix: the passage kept the department written when it was indexed, so the search under the new
collection found nothing. The red service test is in `services/kb-service/tests/test_source_settings.py`.
