# An email with an attached price list answers from the attachment and cites the email

Status: draft. Id: `uc-1016`. Service: `kb-service`. Layers: api.

Short title: An email with an attached price list answers from the attachment and cites the email

## Story

As a builder at a house builder's buying desk, I want to add a supplier's saved email to a knowledge base so that a
question about one item's price is answered from the attached price list and points back to the email it came in.

## People

| Person | Role | Does what |
|---|---|---|
| The builder account | builder | Makes the base, adds the saved email, asks the questions |

## In this example

In this example we will add a saved email from a builders' merchant to a new knowledge base and ask for one item's
price. It assumes an `.eml` file with a subject, a short plain body and one attachment, `prices.csv`, with the heading
row "Item,Unit price" and three items. Everything the run makes carries the run's own prefix and is deleted at the
end, also when a step fails.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder uploads a saved email to Files and adds it to a base, where it is listed by its subject | api | 1-2 | 2 |
| S2 | A question about one item reaches its price from the attached list | api | 3 | 3 |
| S3 | The passage cites the email, and the base lists the email only, with no separate attachment document | api | 4-5 | 4 |

## Preconditions

| Needs | How |
|---|---|
| A running local stack with the knowledge, files, documents and platform services | `make up`, then `make health` |
| The seeded builder | The dev seed; the script signs in as the builder role |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Upload `trade-price-list-march.eml` to Files as a knowledge file | Files takes it |
| 2 | Make a knowledge base and add the email from Files | One document is indexed, titled by the email's subject, "Trade price list for March" |
| 3 | Search the base for "Plasterboard sheet 12.5mm unit price" | A passage holds the item and 9.75 |
| 4 | Read that passage's document, and the base's document list | The passage's title is the email's subject and its document is the email; the base lists `trade-price-list-march.eml` and nothing else |
| 5 | Search the base for a sentence of the email's body | It is found in the same document as the price |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1016-api.py` | passes on a local stack: 7 checks |

The file is made in memory by `kb-service/scripts/format_files.py`, so no real file is committed. No model is called.

## Non-vacuous check

Step 3 fails when an email's attachments are not read: the price is only in `prices.csv`, never in the body, so no
passage holds 9.75. Step 4 fails when the attachment becomes a document of its own: the passage would cite
`prices.csv`, or the base would list two documents. Step 5 passes on the body alone, so a red step 3 beside a green
step 5 names the attachment. Step 4 was seen red once while this page was written, when the check expected the file
name as the title and the passage carried the subject.
