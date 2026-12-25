# A page with a small article keeps its body text

Status: passing. Id: `uc-1014`. Service: `kb-service`. Layers: api.

Short title: A page with a small article keeps its body text

## Story

As a builder at a bank, I want a page whose text sits in the body beside a short news teaser to be indexed whole, so
that a question about a savings rate is answered from the page and not only from the teaser.

## People

| Person | Role | Does what |
|---|---|---|
| The builder | builder | Makes the knowledge base and the source, syncs it, opens each document's pieces and searches the base |

## In this example

In this example we will add one HTML page to a file source with cleaning on: savings rates, with no main element,
three paragraphs in the body and one short article classed as a teaser. It assumes nothing beyond a knowledge base.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds the page to a file source with cleaning on and it is indexed | api | 1 | 1 |
| S2 | All three body paragraphs are indexed, and the teaser with them | api | 2, 3 | 2 |
| S3 | A search for a rate returns the paragraph that states it | api | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL with pgvector, and OPA | `make db-up` |
| kb-service with its files-service and documents-service | `knowledge()` in `lib/html_pages.py`, on the run's own ports and database |

Run: `make usecase-test UC=uc-1014 LAYER=api`.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Create a file source with cleaning on, add `savings-rates.html` and sync | The document is indexed |
| 2 | Open the document's pieces | The Everyday Saver, Fixed Term and interest-date paragraphs are all there |
| 3 | Read the same pieces for the teaser | "The Quay Street branch reopens in March." is there too |
| 4 | Search the base for the Fixed Term account's interest | A passage from the page with "Fixed Term account pays 3.4 percent" |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1014-api.py` | passing |

The pages are HTML files in a file source created with `"cleaning": {"furniture": true, "mainContent": true}`. The
checks read what was indexed from `GET /v1/items/{id}` (`detail.chunks`) and from `POST /v1/knowledge-bases/search`.
No model is called.

## Non-vacuous check

Step 2 fails when the page's one article is taken as its main content however small it is. Seen failing by reading the
same page with the reader as it was before the fix: only "The Quay Street branch reopens in March." was indexed and
the three paragraphs (257 characters) were removed.
