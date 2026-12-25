# A row on page two of a long PDF table answers under its column heading

Status: draft for review.

In this example we will add a freight forwarder's two-page tariff to a new knowledge base and ask for the fee of a lane on its second page. It assumes a text PDF with one ruled table that fills two pages, with the headings "Lane", "Weight band" and "Fee" printed on page one only: page two holds nothing but the table's later rows, in the same column positions.

| Use case | |
|---|---|
| Id | `uc-1260` |
| Area | Knowledge |
| Runs | The HTTP API, from its own script |
| Run it | `make usecase-test UC=uc-1260 LAYER=api` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The builder account | Builder | the `builder` role's seeded person |

## Before you start

| Needs | How |
|---|---|
| A running local stack with the knowledge, files, documents and platform services | `make up`, then `make health` |
| The seeded builder | The dev seed; the script signs in as the builder role |
| The file | Made in memory by the script's builders, so no real file is committed |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds a two-page tariff and it is listed by its file name | api | 1 | 1 |
| S2 | A question about a lane on page two reaches its fee, cited as page 2 | api | 2 | 2 |
| S3 | The page-two rows are read under the table's headings, and page two's first row stays a row | api | 3 | 3 |
| S4 | A lane on page one is still found on page 1 | api | 4 | 4 |

## Steps

### 1. Add the tariff to a new base

Make a knowledge base and add `freight-tariff-2026.pdf` from Files.

Expected: the document is indexed and listed by its file name.

### 2. Ask for a lane on page two

Search the base for "Hull to Gdansk fee".

Expected: a passage of the tariff on page 2 holds EUR 142.

### 3. Read the piece that holds the row

Open the tariff's pieces and read the one on page 2 that holds EUR 142.

Expected: it holds "Lane", "Weight band" and "Fee", which are printed on page one only (check 3); the headings come first, then page two's first row, Hull to Hamburg with EUR 118, then the Gdansk row (check 3a).

### 4. Ask for a lane on page one

Search the base for "Leeds to Antwerp fee".

Expected: a passage on page 1 holds EUR 91.

## What proves it

> [!IMPORTANT]
> Step 3 fails when page two is read on its own: its first row, "Hull to Hamburg, Up to 100 kg, EUR 118", is then taken
> for the headings, and the page-two piece holds no "Lane", "Weight band" or "Fee", since none of them is printed on that
> page. Step 2 fails when the page-two rows are cited as page 1. Step 2 was seen red once while this page was written,
> with a tariff of seven rows: the whole table was one piece, cited as page 1, so the script's tariff now fills both
> pages.

## Skipped and known

| Steps | State | Why |
|---|---|---|
| A short table | Known | A table short enough to fit one piece is one passage, cited by the page it starts on, so a row from page two of a seven-row table is cited as page 1. This page uses 24 rows a page, so page two is a piece of its own |

## Details

| | |
|---|---|
| Services the run starts | None: the script calls the knowledge and files services of the running stack; no model is called |
| Script | `docs/usecases/kb-service/scripts/test-uc-1260-api.py`, 7 checks with its two sign-ins; passes on a local stack |
| File builders | `docs/usecases/kb-service/scripts/format_files.py` |
| Why the script is not beside this page | The runner looks for an api script only in the service folder the registry row names, and a page's own code tabs run only the SDK, command-line and MCP layers |
| What it leaves | Nothing: every name carries the run's own prefix and is deleted at the end, also when a step fails |
