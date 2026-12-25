# A percent in a workbook answers as a percent

Status: draft for review.

In this example we will add a hotel group's rate sheet, an Excel workbook, to a new knowledge base and ask for its occupancy tax rate. It assumes a visible sheet "Rates" whose rate cell stores 0.05 and shows 5.0%, whose nightly rate stores 189 and shows $189.00, and a hidden sheet "Workings" that holds a reference of its own.

| Use case | |
|---|---|
| Id | `uc-1261` |
| Area | Knowledge |
| Runs | The HTTP API, from its own script |
| Run it | `make usecase-test UC=uc-1261 LAYER=api` |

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
| S1 | A builder adds a workbook and it is listed by its file name | api | 1 | 1 |
| S2 | A question about the tax rate reaches 5.0%, as the sheet shows it, and not 0.05 | api | 2 | 2 |
| S3 | A question about the nightly rate reaches $189.00 | api | 3 | 3 |
| S4 | A reference on the visible sheet is found, and the one on the hidden sheet is not | api | 4 | 4 |

## Steps

### 1. Add the workbook to a new base

Make a knowledge base and add `hotel-rate-sheet.xlsx` from Files.

Expected: the document is indexed and listed by its file name.

### 2. Ask for the tax rate

Search the base for "Occupancy tax rate".

Expected: the workbook's passages hold "5.0%" and do not hold "0.05".

### 3. Ask for the nightly rate

Search the base for "Harbour view room nightly rate".

Expected: a passage of the workbook holds "$189.00".

### 4. Look for both references

Search the base for the visible sheet's reference, QZ-3308-TARIFF, then for the hidden sheet's, QZ-7741-MARGIN.

Expected: the first is found in a passage (check 4); the second is in no passage, and no piece of the workbook holds it or the name "Workings" (check 4a).

## What proves it

> [!IMPORTANT]
> Step 2 fails when a cell is read by the number it stores: the passage then holds 0.05 and no "5.0%". Check 4a fails when
> hidden sheets are read. It is paired with check 4, where a reference of the same shape on the visible sheet is found by
> the same kind of search, so 4a cannot pass only because such a reference is never matched. Neither has been seen red:
> both passed on the first run, so the pairing in step 4 is what shows the search can find what check 4a must not.

## Details

| | |
|---|---|
| Services the run starts | None: the script calls the knowledge and files services of the running stack; no model is called |
| Script | `docs/usecases/kb-service/scripts/test-uc-1261-api.py`, 7 checks with its two sign-ins; passes on a local stack |
| File builders | `docs/usecases/kb-service/scripts/format_files.py` |
| Why the script is not beside this page | The runner looks for an api script only in the service folder the registry row names, and a page's own code tabs run only the SDK, command-line and MCP layers |
| What it leaves | Nothing: every name carries the run's own prefix and is deleted at the end, also when a step fails |
