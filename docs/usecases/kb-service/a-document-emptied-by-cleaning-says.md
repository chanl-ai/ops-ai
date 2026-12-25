# A document emptied by cleaning says why

Status: passing. Id: `uc-1017`. Service: `kb-service`. Layers: api.

Short title: A document emptied by cleaning says why

## Story

As a builder at an insurer, I want a page that cleaning emptied to say so, with how much was removed and which
settings did it, so that I change the setting and do not look for a fault in the file.

## People

| Person | Role | Does what |
|---|---|---|
| The builder | builder | Makes the knowledge base and the source, syncs it, opens each document's pieces and searches the base |

## In this example

In this example we will add two HTML pages to a file source with cleaning on: a claims menu that is only a menu, a
cookie banner and a footer; and a page on late claims with the same furniture around an article. It assumes nothing
beyond a knowledge base.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder syncs the source and the page that is only furniture is listed as failed | api | 1 | 1 |
| S2 | Its error says cleaning removed all of its text, with the number of characters | api | 2 | 2 |
| S3 | The document's own page gives the same reason and names the settings to turn off | api | 3 | 3 |
| S4 | A page with an article in the same source is indexed without its furniture | api | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL with pgvector, and OPA | `make db-up` |
| kb-service with its files-service and documents-service | `knowledge()` in `lib/html_pages.py`, on the run's own ports and database |

Run: `make usecase-test UC=uc-1017 LAYER=api`.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Create a file source with cleaning on, add `claims-menu.html` and `telling-us-late.html` and sync | `claims-menu.html` is `failed` |
| 2 | Read the failed document's `error` in the source's list | It says cleaning removed all of the document's text, with a count of characters over 40, and is not "The document has no text to index." |
| 3 | Open the failed document (`GET /v1/items/{id}`) | The same `error`, naming Remove page furniture and Main content only |
| 4 | Open the other document's pieces | It is indexed with the late-claim paragraph; no cookie line and no footer line |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1017-api.py` | passing |

The pages are HTML files in a file source created with `"cleaning": {"furniture": true, "mainContent": true}`. The
checks read what was indexed from `GET /v1/items/{id}` (`detail.chunks`) and from `POST /v1/knowledge-bases/search`.
No model is called.

## Non-vacuous check

Step 2 fails when a document with no text left is always told it has no text: before the change the error was "The
document has no text to index." for this page, as the kb-service test for a page cleaning emptied pinned first
(`services/kb-service/tests/test_cleaning.py`). Step 4 is the paired success: the same cleaning leaves a page with an
article indexed.
