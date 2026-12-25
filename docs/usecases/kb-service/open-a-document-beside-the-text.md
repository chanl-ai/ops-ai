# Open a document beside the text read from it

Status: passing. Id: `uc-956`. Service: `kb-service`. Layers: api, cli, ui.

Short title: Open a document beside the text read from it

## Story

As a knowledge owner checking what an answer was built from, I want to open a document beside the text read from it so
that I can see which words came from the page, which a model wrote from a picture, and which pages were not read.

## People

| Person | Role | Does what |
|---|---|---|
| Maya | builder | Adds a review PDF with a diagram page, a Word note and a deck of pictures, and opens each one |
| William | platform admin | Turns on sending page pictures to a model for the team |

## In this example

In this example Maya adds three files from a claims intake project to a push source: a two-page architecture review
whose second page is a diagram with no text, a decision note written with bold lines instead of heading styles, and a
22-page deck of pictures. It assumes the team's pageImages policy is on and the model alias `extract` may see pictures;
the fake model describes each picture the same way.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | Maya opens the review and the diagram page has a description marked as written by a model, and a question cites page 2 | api | 1 | 1 |
| S2 | Each paragraph of the review knows where its lines sit on its page | api | 2 | 2 |
| S3 | The Word note shows its four sections | api | 3 | 3 |
| S4 | The deck stops at 20 described pages and says the rest were not read, and why | api | 4 | 4 |
| S5 | Maya reads the review's text from the command line | cli | 6 | 6 |
| S6 | Maya opens the review in the console, chooses a paragraph and sees its lines lit on the page, then chooses a line and sees its paragraph selected | ui | 7-8 | 8 |
| S8 | With page pictures off, a drawing-only PDF is indexed with a note that no text was found | api | 12 | 12 |
| S9 | Maya opens a drawing-only PDF, a picture too large to read and a damaged file, and each says what happened | ui | 13 | 13 |
| S10 | Two different drawing-only PDFs in one base each stay their own document | api | 14 | 14 |
| S11 | Maya presses Retry on a failed document and it is read again | ui | 15 | 15 |
| S7 | On a phone a PDF, a markdown file, a CSV and a picture open with their viewer on screen and no tab tapped | ui | 11 | 11 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL with pgvector, OPA | `make db-up` |
| kb-service, files-service, documents-service, platform-service, models-service with the fake OpenAI | the harness's `kb()`, `platform()`, `models()`, `fake_openai()` |

Run: `make usecase-test UC=uc-956 LAYER=api`.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Push `architecture-review.pdf` (a text page, then a picture-only page) and read `GET /v1/items/{id}/text` page by page (`?page=2` for the second); ask the base what sends work to the Intake service | Page 1 is read by text, page 2 by a model; page 2's one block is the model's description with a whole-page box; a citation in the first three is at page 2 |
| 2 | Look at page 1's paragraph | It has one box per line, all on page 1 |
| 3 | Push `decision-note.docx` and read its text | Four sections: Decision, What we did not choose, Who does what, Open risks; no page boxes |
| 4 | Push a 22-page picture deck and read its text | Pages 1 to 20 read by a model, 21 and 22 not read, one note: "Pages 21 to 22 were not read. Not described: this file reached its limit of 20 pages read by a model." |
| 5 | Ask for an item the team does not have | 404 |
| 9 | Push the same review into a restricted source; the alias is cleared only to confidential | Page 2 is not read, and its note says the model is not cleared for this file's sensitivity; no picture is sent |
| 12 | William turns page pictures off; push a PDF whose one page holds no words | It is indexed with no error class, and its warning starts "No text was found" |
| 14 | With pictures still off, push a second, different drawing-only PDF into the same base | Both drawings are indexed with their own "No text was found" warning, and neither is marked a duplicate |
| 16 | Push a two-page PDF with a "Page n of 2" footer whose first page ends mid-sentence, and read its text (written, not run) | "Page n of 2" is only ever a block of its own, never merged with other words |
| 18 | Push the same PDF to a source with page furniture cleaning on, and read its text (written, not run) | No block holds "Page n of 2" |
| 17 | Read the warning and the text of step 12's drawing-only PDF, where the server reads scans (written, not run) | The warning is "No text was found in the picture of page 1, so agents cannot cite it."; the text view is `done`, not a failure |
| 6 | `opsai kb text <item>` on a two-page PDF | The heading as `# Claims intake review`, then `[p1 text] The event queue went live…` and `[p2 text] Replay after an outage…`: every page, though the service answers one at a time |
| 7 | Open `/data/knowledge/documents/{id}` and choose the first paragraph | The paragraph is pressed and its lines are highlighted on page 1 |
| 8 | Choose a highlighted line on the page | Its paragraph is the one pressed |
| 10 | Turn to page 2 | `Page 2 of 2`, and the text shows page 2's paragraph only |
| 11 | At 390 wide open the review, a markdown file, a CSV and a picture | Each one's viewer is on screen, inside the screen's width, with no tab tapped; the text is behind the Text tab |
| 13 | Open a drawing-only PDF, a picture over 50 million pixels and a damaged PDF in the console | The drawing shows its page and says no text was found, with no failure; the large picture says `No readable text.`; the damaged file says `Parse error.` |
| 15 | At 390 wide, press Retry on the damaged file | The file is read again (its `processedAt` moves) |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-956-api.py` | passing |
| cli | `kb-service/scripts/test-uc-956-cli.py` | passing |
| ui | `kb-service/scripts/test-uc-956-ui.mjs` | passing |

## Non-vacuous check

Step 1 fails with `[text, ocr]` or `[text, none]` page sources when documents-service's picture reading is not wired
(`readings.pictures` unset in `ops_documents/__main__.py`), and its citation check fails at page 1 when kb-service does
not break a section at a model page (`SectionBuilder.break_at`); the second was seen red in `tests/test_item_text.py`.

Steps 12 and 13 (drawing) fail with `failed`, `no_text` while kb-service does not recognise a page that
documents-service marked "Not described" as one that was looked at. On a server with no text recognition they expect
that failure, since nobody looked at the page.
