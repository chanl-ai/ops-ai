# An HTML table with merged cells answers with the right column

Status: passing. Id: `uc-1202`. Service: `kb-service`. Layers: api.

Short title: An HTML table with merged cells answers with the right column

## Story

As a builder at a clinic group, I want a fee table with merged cells to be indexed with each value under its own
column, so that a question about a plan's monthly fee is not answered with the joining fee or the region.

## People

| Person | Role | Does what |
|---|---|---|
| The builder | builder | Makes the knowledge base and the source, syncs it, opens each document's pieces and searches the base |

## In this example

In this example we will add two HTML pages to a file source with cleaning on: membership fees, a table where the
region North spans two rows and the Family plan's fee spans two columns; and opening times, a table nested inside a
table used for layout. It assumes nothing beyond a knowledge base.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds both pages and they are indexed | api | 1 | 1 |
| S2 | The row under a cell merged down keeps its columns: Plus is in North and costs 19 dollars a month | api | 2 | 2 |
| S3 | A cell merged across two columns is read once, under the first of them | api | 3 | 3 |
| S4 | A search for a plan returns its row with the fee under Monthly fee | api | 4 | 4 |
| S5 | A table inside a layout table is indexed once | api | 5 | 5 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL with pgvector, and OPA | `make db-up` |
| kb-service with its files-service and documents-service | `knowledge()` in `lib/html_pages.py`, on the run's own ports and database |

Run: `make usecase-test UC=uc-1202 LAYER=api`.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Create a file source with cleaning on, add `membership-fees.html` and `opening-times.html` and sync | Both documents are indexed |
| 2 | Open the fees document's pieces and read the Plus row against the header line | Region North, Monthly fee 19 dollars, Joining fee 40 dollars; Basic reads North and 9 dollars |
| 3 | Read the Family row the same way | Region South, Monthly fee "32 dollars, joining included", which appears once |
| 4 | Search the base for the Plus plan's monthly fee | A passage from the fees page whose Plus row reads 19 dollars under Monthly fee and North under Region |
| 5 | Open the opening times document's pieces | The paragraph and each clinic's row appear once |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1202-api.py` | passing |

The pages are HTML files in a file source created with `"cleaning": {"furniture": true, "mainContent": true}`. The
checks read what was indexed from `GET /v1/items/{id}` (`detail.chunks`) and from `POST /v1/knowledge-bases/search`.
No model is called. A table is indexed one line a row, its cells joined by ` | ` under a header line; the script reads
a row against that header.

## Non-vacuous check

Step 2 fails when a cell merged down is read on its first row only. Seen failing by reading the same page with the
reader as it was before the fix: the Plus row held only Plus, 19 dollars and 40 dollars, which puts 19 dollars under
Region and 40 dollars under Monthly fee. Step 5 fails when the outer table reads its nested table's cells as its own:
before the fix the clinics' rows were indexed twice.
