# A document read lists every field in its order with a mark for how it was read, and shows lists and groups in place

Status: draft. Id: `uc-1006`. Service: `agents-service`. Layers: ui.

Short title: A reviewer sees a read in the type's own order, with a mark on each value that needs a check and lists shown as rows

## Story

As a reviewer, I want a document read to list its fields in the order the document type declares them, with a mark on each
value that needs a check and the rows of a list where they sit, so that I can see why a value needs me without hunting
for it.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Reads an invoice with a list of line items and opens the read in Files |
| Maya Okafor | member | Opens the same extraction in Human Tasks (Open: no demo workflow reads a list yet) |

## In this example

In this example we will read a harbour dock invoice whose type has a list of line items, and open the read in the Files
panel at 1440 and 390 wide. It assumes the demo stack. The script adds the dock invoice's answer to the documents
fixtures' fake-model rules (the same text and answer as `docs/usecases/lib/dock_invoice.py`) and creates the dock invoice
type when it is missing.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder opens a read and sees its fields in the type's order, the list as rows under its heading | ui | 1, 2 | 2 |
| S2 | The same read is as readable on a phone: no sideways scrolling and the rows still follow their list | ui | 3 | 3 |
| S3 | A reviewer opens a read with a judged field and sees both readers and the judge's choice | ui | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| The demo stack with a fake model that answers the dock invoice | `make usecase-test UC=uc-1006 LAYER=ui` starts it; the script writes the rules folder |
| Sign-in as a builder | James Richardson, `j.richardson@harborpine.example` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James uploads the dock invoice, makes its type if missing and reads it | The read is done and holds a `line_items` list of four rows |
| 2 | He opens the file's Preview and Fields tabs at 1440 | The fields come in the type's order (invoice, line items, total), the list has a heading with its row count and four rows each followed by their cells, and the total comes after the last row |
| 3 | He opens the Fields tab at 390 wide | The page does not scroll sideways and the list heading and its rows are still on the page |
| 4 | **Open.** A reviewer opens a read with a judged field in Human Tasks | The row carries the mark "Judge chose" and a line with the first reader, the second reader and the judge. The demo has no fake-model answer for two disagreeing readers and no workflow that reads a list, so the step stays Open until one exists |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `agents-service/scripts/test-uc-1006-ui.mjs` | written, not run; step 4 Open |

## Non-vacuous check

Step 2 asserts the list's heading and its four rows between the invoice number and the total. Before this change a list
was drawn as one cell with no rows, so that assertion fails on the old screen. Not yet seen failing: the script has not
been run.
