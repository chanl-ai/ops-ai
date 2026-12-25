# Twelve awkward documents keep their text

Status: failing. Id: `uc-1200`. Service: `kb-service`. Layers: api.

Short title: Twelve awkward documents keep their text

## Story

As a builder at a bank, I want the awkward documents a team really has (a page inside one form, a merged table, a
Windows text file, a folded question) to be indexed with their text whole, so that a new source needs no settings
before its answers can be trusted.

## People

| Person | Role | Does what |
|---|---|---|
| The builder | builder | Makes the knowledge base and both sources, adds the files, syncs, pushes one item and reads each document |

## In this example

In this example we will add eleven files to a file source created with no cleaning choices, so it cleans as any new
source does, and push one item to a push source. It assumes nothing beyond a knowledge base.

| File | What is awkward about it |
|---|---|
| `wards.html` | The whole page body is inside one `<form>` |
| `rates.html` | Three paragraphs of rates in the body and one short `<article>` of news |
| `tariff.html` | A header cell merged over two columns and a cell merged over two rows |
| `steps.html` | A numbered list with a nested list |
| `fees.txt` | A sentence that starts with "Copyright" above a copyright line |
| `limits.txt` | A sentence holding `<` and `>` |
| `notice.html` | The content is a `<section class="fee-banner">` inside `<main>` |
| `runbook.md` | A heading underlined with `===`, a nested list and a code block whose first line starts with `#` |
| `faq.html` | A question and its answer inside `<details>` and `<summary>` |
| `menu.txt` | Encoded as Windows-1252, with `é` and `€` |
| `only-menu.html` | Only a `<nav>` menu |
| Pushed item `a1` | Sent with the title "Branch hours" |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds web pages built in unusual ways and each keeps its sentences | api | 1, 2, 7, 9 | 1 |
| S2 | A merged table and a numbered list keep their shape | api | 3, 4 | 3 |
| S3 | Text and Markdown files keep their sentences, characters and headings, and lose only the copyright line | api | 5, 6, 8, 10 | 5 |
| S4 | A page that is only a menu is failed with the reason | api | 11 | 11 |
| S5 | A pushed item keeps the title it was sent with | api | 12 | 12 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL with pgvector, and OPA | `make db-up` |
| kb-service with its files-service and documents-service | `knowledge()` in `lib/html_pages.py`, on the run's own ports and database |

Run: `make usecase-test UC=uc-1200 LAYER=api`.

## Steps and expected results

Before step 1 the builder creates a knowledge base and a file source with no cleaning choices, adds the eleven files,
syncs and waits until every document is indexed or failed.

| # | Step | Expected |
|---|---|---|
| 1 | Read `wards.html` | "Wards are open to visitors from 2 pm to 8 pm every day." is there |
| 2 | Read `rates.html` | "3.1 percent", "4.4 percent" and "last working day" are there |
| 3 | Read the table rows of `tariff.html` against the line that holds Road and Air | Standard reads 40 dollars under Road and 90 dollars under Air, Half reads 25 and 60 dollars, and both rows begin with Pallet |
| 4 | Read `steps.html` | "1." and "2." with their steps, the two nested items marked "- ", then "3.", in that order |
| 5 | Read `fees.txt` | "Copyright fees are 40 dollars a page." is there; "Copyright 2026 Example Bank" is not |
| 6 | Read `limits.txt` | "Approve when rate < 5 and term > 3." is there whole |
| 7 | Read `notice.html` | "The late fee is 25 dollars." is there |
| 8 | Read `runbook.md` | "Restart the queue" is a heading; "# not a heading" is in the text and is no heading |
| 9 | Read `faq.html` | "How do I close an account?" and "Visit a branch." are there |
| 10 | Read `menu.txt` | "Café visits cost 12 €." is there with the same characters |
| 11 | Open `only-menu.html` in the source's documents | It is failed, and its reason starts "Cleaning removed" |
| 12 | Create a push source and push `{"name": "a1", "title": "Branch hours", "text": "Open 9 to 5."}` | The document's title is "Branch hours" |

Not covered yet: the six-page PDF and the removed-text comparison are not in this use case yet.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1200-api.py` | 10 of 12 steps pass; 5 and 11 fail until a source created with no cleaning choices is cleaned |

The file source is created by `POST /v1/sources` with no `cleaning` field. To read a document the script asks
`GET /v1/items/{id}/text` (every page's sections and blocks) and `GET /v1/items/{id}/chunks` (the indexed pieces); a
sentence counts as there when it is in both. A heading is a section's `headingPath` in the text. A table is one line a
row, its cells joined by ` | `. The pushed item goes to `POST /v1/sources/{id}/items` and its title is read from
`GET /v1/items/{id}`. No model is called. Each check reports on its own: a document that failed reads as empty, so
its step fails and the others still run. The run's services and database are its own and go with it.

## Non-vacuous check

Step 5 fails in both directions: when cleaning drops a sentence because it starts like boilerplate, and when a new
source does not drop the copyright line. Step 11 guards the others: it fails when a document with nothing left to
index is listed as indexed. Step 3 fails when a merged cell shifts the cells after it into the wrong column. Steps 5
and 11 were seen failing on a source that got no cleaning: the copyright line and the menu were indexed.
