# A percent in a workbook answers as a percent

Status: draft. Id: `uc-1014`. Service: `kb-service`. Layers: api.

Short title: A percent in a workbook answers as a percent

## Story

As a builder at a hotel group, I want to add our rate sheet workbook to a knowledge base so that staff read the tax
rate and the room rate as the sheet shows them, and never see the workings on a sheet we hid.

## People

| Person | Role | Does what |
|---|---|---|
| The builder account | builder | Makes the base, adds the workbook, asks the questions |

## In this example

In this example we will add a hotel's rate sheet, an Excel workbook, to a new knowledge base and ask for its occupancy
tax rate. It assumes a visible sheet "Rates" whose rate cell stores 0.05 and shows 5.0%, whose nightly rate stores 189
and shows $189.00, and a hidden sheet "Workings" that holds a reference of its own. Everything the run makes carries
the run's own prefix and is deleted at the end, also when a step fails.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds a workbook and it is listed by its file name | api | 1 | 1 |
| S2 | A question about the tax rate reaches 5.0%, as the sheet shows it, and not 0.05 | api | 2 | 2 |
| S3 | A question about the nightly rate reaches $189.00 | api | 3 | 3 |
| S4 | A reference on the visible sheet is found, and the one on the hidden sheet is not | api | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| A running local stack with the knowledge, files, documents and platform services | `make up`, then `make health` |
| The seeded builder | The dev seed; the script signs in as the builder role |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Make a knowledge base and add `hotel-rate-sheet.xlsx` from Files | The document is indexed and listed by its file name |
| 2 | Search the base for "Occupancy tax rate" | The workbook's passages hold "5.0%" and do not hold "0.05" |
| 3 | Search the base for "Harbour view room nightly rate" | A passage of the workbook holds "$189.00" |
| 4 | Search the base for the visible sheet's reference, QZ-3308-TARIFF, then for the hidden sheet's, QZ-7741-MARGIN | The first is found in a passage (4); the second is in no passage, and no piece of the workbook holds it or the name "Workings" (4a) |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1014-api.py` | passes on a local stack: 7 checks |

The file is made in memory by `kb-service/scripts/format_files.py`, so no real file is committed. No model is called.

## Non-vacuous check

Step 2 fails when a cell is read by the number it stores: the passage then holds 0.05 and no "5.0%". Step 4a fails when
hidden sheets are read. It is paired with step 4, where a reference of the same shape on the visible sheet is found by
the same kind of search, so 4a cannot pass only because such a reference is never matched. Neither has been seen red:
both passed on the first run, so the pairing in step 4 is what shows the search can find what step 4a must not.
