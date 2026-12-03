# Delete a knowledge base and free its documents

Status: draft. Id: `uc-990`. Service: `kb-service`. Layers: api.

Short title: Delete a knowledge base and free its documents

## Story

As a builder, I want deleting a knowledge base to delete the pages and documents I added to it, so that their files
can be deleted in Files and nothing stays behind for a base that is gone.

## People

| Person | Role | Does what |
|---|---|---|
| Maya | builder | Writes a page into a new base, then deletes the base |
| Ravi | viewer | Tries to delete the base |
| Sam | admin | Deletes the page's file in Files once the base is gone |

## In this example

In this example we will write one Per diem page into a travel base, delete the base, and delete the page's file in
Files. It runs on the target stack's kb-service and files-service and calls no model.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A viewer cannot delete a base | api | 1, 2 | 2 |
| S2 | Deleting the base deletes the pages source it made | api | 3 | 3 |
| S3 | The page's file is free to delete in Files | api | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| The stack, with builder, viewer and admin people | `make up` (locally) or the box's stack |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Maya creates a base and writes a page into it, and waits for it to index | The base reads one "<base> pages" source holding the page |
| 2 | Ravi sends `DELETE /v1/knowledge-bases/{id}` | 403; the base and its pages source stay |
| 3 | Maya sends `DELETE /v1/knowledge-bases/{id}` | 204; the pages source answers 404 |
| 4 | Sam sends `DELETE /v1/files/{fileId}` for the page's file | 204, not 409 "in use" |

A source another base reads staying (in the same team or another), and a syncing source answering 409 while the base
stays, are proved in `services/kb-service/tests/test_delete_base.py`; a use case acts in one team and cannot hold a
sync open.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-990-api.py` | written |

## Non-vacuous check

Step 3 fails when the base delete leaves its own sources: the pages source still answers 200, and step 4 answers 409
because the source still holds the file. Seen red on the unit tests of the same case with the `_own_sources` loop
taken out of `remove_base`.
