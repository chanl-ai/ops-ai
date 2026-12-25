# A row on page two of a long PDF table answers under its column heading

Status: draft. Id: `uc-1013`. Service: `kb-service`. Layers: api.

Short title: A row on page two of a long PDF table answers under its column heading

## Story

As a builder at a freight forwarder, I want to add our two-page tariff to a knowledge base so that a question about a
lane near the end of the table gets its fee under the right column heading, with the page it is printed on.

## People

| Person | Role | Does what |
|---|---|---|
| The builder account | builder | Makes the base, adds the tariff, asks the questions |

## In this example

In this example we will add a freight tariff to a new knowledge base and ask for the fee of a lane on its second page.
It assumes a text PDF with one ruled table that fills two pages, and that the headings "Lane", "Weight band" and "Fee"
are printed on page one only: page two holds nothing but the table's later rows, in the same column positions.
Everything the run makes carries the run's own prefix and is deleted at the end, also when a step fails.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds a two-page tariff and it is listed by its file name | api | 1 | 1 |
| S2 | A question about a lane on page two reaches its fee, cited as page 2 | api | 2 | 2 |
| S3 | The page-two rows are read under the table's headings, and page two's first row stays a row | api | 3 | 3 |
| S4 | A lane on page one is still found on page 1 | api | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| A running local stack with the knowledge, files, documents and platform services | `make up`, then `make health` |
| The seeded builder | The dev seed; the script signs in as the builder role |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Make a knowledge base and add `freight-tariff-2026.pdf` from Files | The document is indexed and listed by its file name |
| 2 | Search the base for "Hull to Gdansk fee" | A passage of the tariff on page 2 holds EUR 142 |
| 3 | Open the tariff's pieces and read the one on page 2 that holds EUR 142 | It holds "Lane", "Weight band" and "Fee", which are printed on page one only (3); the headings come first, then page two's first row, Hull to Hamburg with EUR 118, then the Gdansk row (3a) |
| 4 | Search the base for "Leeds to Antwerp fee" | A passage on page 1 holds EUR 91 |

## Skipped and known

| Steps | State | Why |
|---|---|---|
| A short table | Known | A table short enough to fit one piece is one passage, cited by the page it starts on, so a row from page two of a seven-row table is cited as page 1. This page uses 24 rows a page, so page two is a piece of its own |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1013-api.py` | passes on a local stack: 7 checks |

The file is made in memory by `kb-service/scripts/format_files.py`, so no real file is committed. No model is called.

## Non-vacuous check

Step 3 fails when page two is read on its own: its first row, "Hull to Hamburg, Up to 100 kg, EUR 118", is then taken
for the headings, and the page-two piece holds no "Lane", "Weight band" or "Fee", since none of them is printed on that
page. Step 2 fails when the page-two rows are cited as page 1. Step 2 was seen red once while this page was written,
with a tariff of seven rows: the whole table was one piece, cited as page 1, so the script's tariff now fills both
pages.
