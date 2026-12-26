# A knowledge base writes a cited answer in its test

Status: draft. Id: `uc-985`. Service: `kb-service`. Layers: api.

Short title: A knowledge base writes a cited answer in its test

## Story

As a knowledge owner, I want testing my base to show the answer it writes from the passages it found, so that I can see
what a person asking it would be told before an agent uses it.

## People

| Person | Role | Does what |
|---|---|---|
| Maya | Builder, owner of the Payments base | Adds a page, asks questions in the base's test, changes what the base gives back |

## In this example

In this example we will add a wire fees page whose fee sits past the first 280 characters, ask the base what an
international wire costs, and read the answer it writes. It assumes models-service is reachable from kb-service; a fake
OpenAI stands in for the provider.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | Maya asks her base a question and reads a written answer that states the fee and cites the page | api | 1 | 1 |
| S2 | An answer that cites none of the passages is withheld and the base's no-answer message is said | api | 2 | 2 |
| S3 | With the base set to give back passages, no answer is written and the passages come back | api | 3 | 3 |
| S4 | A question answered by one row of a long fee table gets the whole row back, not a value cut off partway through it | api | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL with pgvector | `make db-up` |
| A target stack (a box or staging) whose `default` chat alias answers from the demo fake OpenAI; the base names it as its query model | `make usecase-test UC=uc-985 LAYER=api` on the box; the knowledge rules are in `services/models-service/seed/demo-fake-openai/script.json` |
| Staging | `make usecase-test UC=uc-985 LAYER=api ENV=staging`; signs in as the builder role account, writes only in the roles team, names everything with the run's prefix, and deletes it all when the run ends, also when a step fails; the last check lists the team and fails if anything under the prefix is left |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Ask "what does an international wire cost" (`POST /v1/knowledge-bases/{id}/query`) | The answer states the 45 dollar fee with `[1]`, citation 1 is Wire fees, `shape` is `answer_with_citations` |
| 2 | Ask "who signs off an international wire"; the model answers without a citation | The answer is the base's no-answer message |
| 3 | Set the base's answer shape to `chunks` and ask step 1's question again | `shape` is `chunks`, `synthesisMs` is 0, the chunks are returned |
| 4 | Add a long fee table to a source that splits one piece per row (`ingest.strategies` `table_rows`) and ask for one currency's fee | A returned passage holds that currency's whole row, up to its last cell |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-985-api.py` | written, not yet run on a box |

## Non-vacuous check

Step 1 fails on the route before this change: it returned the top passage's 280-character snippet, which ends before
the fee, with `shape` `chunks`. The same failure is shown by `services/kb-service/tests/test_query_answer.py`, seen red
before the fix.

Step 4 fails when the table goes into a source on the default split. The table's ten currencies repeat four times and
its rows differ only by a digit (Swiss franc 1 and Swiss franc 4), so its six pieces match a question alike and the
base returns two of them; the piece that holds the asked row whole exists and is not among them. One piece per row
gives each row its own match. A table in a source on the default split still gets the wrong rows back; this step
proves the row split works, and does not change what a table gets by default.
