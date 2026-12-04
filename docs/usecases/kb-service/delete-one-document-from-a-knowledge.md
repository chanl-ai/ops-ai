# Delete one document from a knowledge base

Status: draft. Id: `uc-986`. Service: `kb-service`. Layers: api.

Short title: Delete one document from a knowledge base

## Story

As a builder, I want to delete one out-of-date document from a source so that no base it feeds cites it again, without
removing the whole source.

## People

| Person | Role | Does what |
|---|---|---|
| Maya | builder | Holds two payment pages in a text source feeding two bases, and deletes one |
| Ravi | viewer | Tries to delete the page |

## In this example

In this example we will delete the Wire fees page from a text source that feeds two knowledge bases, then sync the
source. It runs on the target stack's kb-service and calls no model.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A viewer cannot delete a document | api | 1 | 1 |
| S2 | A person in another team cannot delete the document, and the bases still find it | api | 2 | 2 |
| S3 | A builder deletes the document and it leaves search in every base | api | 3 | 3 |
| S4 | The next sync does not read it back | api | 4, 5 | 4 |

## Preconditions

| Needs | How |
|---|---|
| The stack, with builder and viewer people | `make up` (locally) or the box's stack |
| Staging | `make usecase-test UC=uc-986 LAYER=api ENV=staging`; signs in as the builder and viewer role accounts, writes only in the roles team, names everything with the run's prefix, and deletes it all when the run ends, also when a step fails; the last check lists the team and fails if anything under the prefix is left |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Ravi sends `DELETE /v1/items/{id}` for Wire fees | 403; both bases still find Wire fees |
| 2 | An admin of the Security team sends `DELETE /v1/items/{id}` for Wire fees | 403 or 404; both bases still find Wire fees |
| 3 | Maya sends `DELETE /v1/items/{id}` | 204; a search of either base no longer finds Wire fees |
| 4 | Maya syncs the source | The source holds only Card limits; neither base finds Wire fees |
| 5 | Maya opens the deleted document | 404 |

Step 2 runs on a local stack only: the staging role accounts all sit in one team, so it prints SKIP there. A website page staying gone until its tombstone is lifted are proved in
`services/kb-service/tests/test_delete_document.py`; a use case acts in one team and the target has no test website.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-986-api.py` | written |

## Non-vacuous check

Step 4 fails when the delete removes the item but leaves its file in the source: the sync reads the file back and
Wire fees returns. Seen red on the unit test of the same case with `drop_files` taken out of `delete_item`.
