# Delete one document from a knowledge base

Status: draft. Id: `uc-986`. Service: `kb-service`. Layers: api, cli.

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
| S5 | A builder deletes one document with `opsai kb` and it leaves search | cli | 6-10 | 9 |
| S6 | The plain `opsai kb search` view names each passage's piece number and place | cli | 11 | 11 |
| S7 | A builder narrows one search with `opsai kb search` options | cli | 12, 13 | 12 |

## Preconditions

| Needs | How |
|---|---|
| The stack, with builder and viewer people | `make up` (locally) or the box's stack |
| Staging | `make usecase-test UC=uc-986 LAYER=api ENV=staging`; signs in as the builder and viewer role accounts, writes only in the roles team, names everything with the run's prefix, and deletes it all when the run ends, also when a step fails; the last check lists the team and fails if anything under the prefix is left |
| The command line | `make usecase-test UC=uc-986 LAYER=cli`; starts its own kb-service with its files-service and documents-service, signs in from a saved profile, calls no model, and runs on a local stack only |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Ravi sends `DELETE /v1/items/{id}` for Wire fees | 403; both bases still find Wire fees |
| 2 | An admin of the Security team sends `DELETE /v1/items/{id}` for Wire fees | 403 or 404; both bases still find Wire fees |
| 3 | Maya sends `DELETE /v1/items/{id}` | 204; a search of either base no longer finds Wire fees |
| 4 | Maya syncs the source | The source holds only Card limits; neither base finds Wire fees |
| 5 | Maya opens the deleted document | 404 |
| 6 | Maya runs `opsai kb create`, `opsai kb add-source` and `opsai kb push` twice, for Wire fees and Card limits | A base and a push source holding two documents, both `created` |
| 7 | `opsai kb documents` and `opsai kb search` for the wire fee | Both documents are listed, Wire fees with the id the push gave; the search finds the wire fee |
| 8 | `opsai kb delete-document <id>` with Wire fees' id | Exits 0 |
| 9 | `opsai kb search` for the wire fee and `opsai kb documents` | No passage is Wire fees or holds its text; Card limits is still found and is the only document listed |
| 10 | `opsai kb delete-document <id>` again with the same id | Exits non-zero with the service's answer for a missing document, not the command's usage text |
| 11 | `opsai kb search` for the card limit, once with `--json` and once as the plain view | Each passage the JSON lists has a piece number from 1 and a place; the plain view prints `#<piece number> <place>` for each |
| 12 | `opsai kb search` for "debit card overdraft", then again with `--keyword-floor 0.9`, with `--collection mortgages` and with `--filter region=north` | The plain search finds Card limits; each narrowed search returns no passage |
| 13 | `opsai kb search` with `--filter region` | Exits non-zero and names the filter; nothing is searched |

Step 2 runs on a local stack only: the staging role accounts all sit in one team, so it prints SKIP there. A website page staying gone until its tombstone is lifted are proved in
`services/kb-service/tests/test_delete_document.py`; a use case acts in one team and the target has no test website.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-986-api.py` | written |
| cli | `kb-service/scripts/test-uc-986-cli.py` | passing |

## Skipped steps

Step 2 prints SKIP on staging, which has no second team's account. A SKIP fails the run unless this table names the
layer, so the api layer passes on staging with step 2 not run; a local stack runs it. The cli layer prints no SKIP and
is not named.

| Run | |
|---|---|
| Skippable layers | api |

## Non-vacuous check

Step 4 fails when the delete removes the item but leaves its file in the source: the sync reads the file back and
Wire fees returns. Seen red on the unit test of the same case with `drop_files` taken out of `delete_item`.

Step 8 fails while `opsai kb` has no `delete-document` verb. Seen red on the command line as it is, with exit 2 and
`opsai kb: error: argument verb: invalid choice: 'delete-document'`; steps 6 and 7 pass in that run, so the red is the
missing verb and not the setup. Step 10 also requires step 8's exit 0 and no usage text on stderr, because the command's
own unknown-verb error is non-zero too.

Step 11 fails when the command's plain search view drops a passage's piece number or place: the `--json` search lists
`pieceNumber` and `location` for the Card limits passage and the plain output has no `#<piece number> <place>` for it.
Seen red on box-1 at 2fa8cae0c with only `answer.get("passages") or` taken out of `_answer` in `kb.py` (run
20261213-212927): steps 6 to 10 passed and step 11 failed, the plain line reading `0.01639 Card limits Card limits >
Limits: ...` with no `#1`. With `kb.py` put back to develop's version the same step fails too (run 20261213-212743, with
steps 8 to 10 failing on the missing verb). With the file as it is, the run at the same commit passed all 6 cli checks
(run 20261213-211128).

Step 12 fails when `opsai kb search` drops `--keyword-floor`, `--collection` or `--filter`: the narrowed searches then
return the Card limits passage the plain search finds. Seen red with the command made to send the question alone: steps
6 to 11 passed, step 12 failed with the passage in each narrowed reply, and step 13 failed with exit 0.
