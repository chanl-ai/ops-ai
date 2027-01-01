# An email with an attached price list answers from the attachment and cites the email

Status: draft for review.

In this example we will add a builders' merchant's saved email to a house builder's new knowledge base and ask for one item's price. It assumes an `.eml` file with a subject, a short plain body and one attachment, `prices.csv`, with the heading row "Item,Unit price" and three items.

| Use case | |
|---|---|
| Id | `uc-1263` |
| Area | Knowledge |
| Runs | The HTTP API, from its own script |
| Run it | `make usecase-test UC=uc-1263 LAYER=api` |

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
| S1 | A builder uploads a saved email to Files and adds it to a base, where it is listed by its subject | api | 1-2 | 2 |
| S2 | A question about one item reaches its price from the attached list | api | 3 | 3 |
| S3 | The passage cites the email, and the base lists the email only, with no separate attachment document | api | 4-5 | 4 |

## Steps

### 1. Put the saved email in Files

Upload `trade-price-list-march.eml` to Files as a knowledge file.

Expected: Files takes it.

### 2. Add it to a new base

Make a knowledge base and add the email from Files.

Expected: one document is indexed, titled by the email's subject, "Trade price list for March".

### 3. Ask for one item's price

Search the base for "Plasterboard sheet 12.5mm unit price".

Expected: a passage holds the item and 9.75.

### 4. Read what the passage cites

Read that passage's document, and the base's document list.

Expected: the passage's title is the email's subject and its document is the email; the base lists `trade-price-list-march.eml` and nothing else.

### 5. Ask for a sentence of the body

Search the base for a sentence of the email's body.

Expected: it is found in the same document as the price.

## What proves it

> [!IMPORTANT]
> Step 3 fails when an email's attachments are not read: the price is only in `prices.csv`, never in the body, so no
> passage holds 9.75. Step 4 fails when the attachment becomes a document of its own: the passage would cite
> `prices.csv`, or the base would list two documents. Step 5 passes on the body alone, so a red step 3 beside a green
> step 5 names the attachment. Step 4 was seen red once while this page was written, when the check expected the file
> name as the title and the passage carried the subject.

## Details

| | |
|---|---|
| Services the run starts | None: the script calls the knowledge and files services of the running stack; no model is called |
| Script | `docs/usecases/kb-service/scripts/test-uc-1263-api.py`, 7 checks with its two sign-ins; passes on a local stack |
| File builders | `docs/usecases/kb-service/scripts/format_files.py` |
| Why the script is not beside this page | The runner looks for an api script only in the service folder the registry row names, and a page's own code tabs run only the SDK, command-line and MCP layers |
| What it leaves | Nothing: every name carries the run's own prefix and is deleted at the end, also when a step fails |
