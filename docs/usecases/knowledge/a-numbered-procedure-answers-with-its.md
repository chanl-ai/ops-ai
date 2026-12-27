# A numbered procedure answers with its step numbers

Status: passing. Id: `uc-1206`. Service: `kb-service`. Layers: api.

Short title: A numbered procedure answers with its step numbers

## Story

As a builder at a freight firm, I want a numbered procedure to be indexed with its numbers and its sub-items, so that
an answer can say "step 3" and a depot clerk can find the step on the page.

## People

| Person | Role | Does what |
|---|---|---|
| The builder | builder | Makes the knowledge base and the source, syncs it, opens each document's pieces and searches the base |

## In this example

In this example we will add one HTML page to a file source with cleaning on: booking a pallet collection, an ordered
list of three steps whose second step has two sub-items, and a bullet that holds a small table of size limits. It
assumes nothing beyond a knowledge base.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds the page and it is indexed | api | 1 | 1 |
| S2 | Each step is indexed with its number, in order | api | 2 | 2 |
| S3 | The sub-items of step 2 are indexed with their markers, under their step | api | 3 | 3 |
| S4 | A table inside a list item is indexed with its header and cells | api | 4 | 4 |
| S5 | A search for a step returns the passage with the step's number | api | 5 | 5 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL with pgvector, and OPA | `make db-up` |
| kb-service with its files-service and documents-service | `knowledge()` in `lib/html_pages.py`, on the run's own ports and database |

Run: `make usecase-test UC=uc-1206 LAYER=api`.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Create a file source with cleaning on, add `book-a-pallet-collection.html` and sync | The document is indexed |
| 2 | Open the document's pieces | Lines starting `1. `, `2. ` and `3. ` hold the three steps, in that order |
| 3 | Read the lines between steps 2 and 3 | `- Morning, from 7 am to noon.` and `- Afternoon, from noon to 5 pm.` |
| 4 | Read the pieces for the size limits | A header line `Pallet type \| Maximum weight` and a row `Standard \| 900 kilograms` |
| 5 | Search the base for what to hand to the driver | A passage from the page holding `3. Print the collection note and hand it to the driver.` |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1206-api.py` | passing |

The pages are HTML files in a file source created with `"cleaning": {"furniture": true, "mainContent": true}`. The
checks read what was indexed from `GET /v1/items/{id}` (`detail.chunks`) and from `POST /v1/knowledge-bases/search`.
No model is called.

## Non-vacuous check

Step 2 fails when a list item is read as a plain line. Seen failing by reading the same page with the reader as it was
before the fix: the steps had no numbers, step 2 and its sub-items were one line with no markers, and the table was
one run of words ("Pallet type Maximum weight Standard 900 kilograms"), so steps 3 and 4 fail with it.
