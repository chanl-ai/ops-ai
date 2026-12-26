# Open one document in the sheet and on its page and read it the same

Status: draft. Id: `uc-993`. Service: `kb-service`. Layers: ui.

Short title: Open one document in the sheet and on its page and read it the same

## Story

As a builder, I want a document to read the same in the side sheet and on its own page, so that I never wonder which
view is telling me the truth.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Opens a PDF and a damaged PDF from a knowledge base, in the sheet and on the page |

## In this example

In this example we will add a good PDF and a damaged PDF to a base through the API, open each in the sheet and on its
page, and compare what each says. It assumes the console signed in as James and the stack of `make usecase-test`.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | The sheet and the page show the same notices and the same text for one document | ui | 1, 2 | 2 |
| S2 | The first page of a PDF is on screen within 3 seconds | ui | 3 | 3 |
| S3 | A document that is not there reads as one plain sentence | ui | 4 | 4 |
| S4 | At phone width a Text and Original switch replaces the two panes | ui | 5 | 5 |
| S5 | A document that failed to read says why and offers Retry, in both views | ui | 6 | 6 |
| S6 | A view-only member sees no verify, owner or delete in the sheet | ui | 7 | 7 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Open the damaged PDF in the sheet, then on its page | Both show the failed notice with the same title and a Retry; in the sheet, the first Tab stays inside it; the page does not also say it is still being read or show v0 |
| 2 | Open the good PDF in the sheet, then on its page | The first words of its text are the same in both |
| 3 | Open the good PDF's page and time it | Page 1 is drawn in 3 seconds or less |
| 4 | Open a document id that does not exist | One sentence: not found, it may have been deleted, go back and choose another; no error text |
| 5 | Open the good PDF's page at 390 wide | A Text and Original switch shows, one pane at a time |
| 6 | Press Retry on the damaged PDF's notice | The click is accepted and the notice stays honest while the source syncs |
| 7 | Sign in as a viewer and open the good PDF in the sheet | The sheet opens with no Verify, Set owner or Delete |
| 8 | As James, open Set owner in the sheet, cancel, then press Verify and give a review date | The dialog says the owner answers for what the document says; the toast names the review date that was given |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `kb-service/scripts/test-uc-993-ui.mjs` | written |

## Non-vacuous check

Step 1 compares the notice text of two views drawn by one model (`document-core.ts`); making the page drop a notice
fails it.
