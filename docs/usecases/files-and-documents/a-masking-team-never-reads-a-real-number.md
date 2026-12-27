# A masking team never reads a real number from a document

Status: current.

A team that masks personal data (the `aiStepsMaskPersonalData` policy, on until the team turns it off) reads a file's
text with every phone number, social security number and account number shown as a placeholder: in the page text, in
each block, table cell and word of the layout, and in the fields of a read. A service or an API key working for the
team reads the values as printed, so a workflow step and the knowledge index are never handed placeholders. Another
team of the same workspace reads nothing of the file at all.

| Use case | |
|---|---|
| Id | `uc-1320` |
| Area | Files and documents |
| Service | `documents-service` |
| Layers | api, ui |
| Run it | `make usecase-test UC=uc-1320 LAYER=api`, then `LAYER=ui` |

Two teams of one workspace take part: North (`team_ops`) and South (`team_cards`). Neither changed the policy, so both
mask. The script draws both files itself as PDFs with a text layer, so no OCR runs:

| File | Holds |
|---|---|
| `clinic-letter.pdf` | The lines `Phone (212) 555-0148` and `SSN 123-45-6789`, and the sentence `Next visit in March` |
| `freight-invoice.pdf` | The line `Carrier Bluewater Freight Lines` and a table with the row `Account number`, `000123456789` |

The page image is a picture and is not masked.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A member of a masking team reads a file's text and layout without one real phone, social security or account number | api | 1, 2, 11 | 2 |
| S2 | A service working for the same team reads the same routes with every value as printed | api | 3 | 3 |
| S3 | A member of another team reads nothing of the file, and deleting one team's copy leaves the other team's alone | api | 4, 5 | 4 |
| S4 | A member corrects one field of a read and saves the record as shown, and the masked value stays as stored | api | 6, 7 | 6 |
| S5 | A read the model declined shows a fixed sentence and a code, never the model's words | api | 8 | 8 |
| S6 | A member opens a file's Text tab in the console and reads placeholders where the numbers were | ui | 9 | 9 |
| S7 | A member opens a read made without a document type and is told its values are hidden, with an offer to extract again and nothing to rename or save | ui | 10 | 10 |
| S8 | An API key of the same team is refused on each of those routes and reads none of the file | api | 12 | 12 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| A model | None: the run starts its own models-service on a scripted model, which answers the invoice's two fields as printed and declines the letter in words that quote it. The ui layer's scripted model also proposes two fields for the invoice, in marked words no page prints, and reads the carrier and the account number by them |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | A member of North uploads both files, asks for their readings (`POST /v1/documents/readings`) and reads each one (`GET /v1/documents/readings/{fileId}`) | Both done; `Next visit in March` is in the letter's text; `555-0148`, `123-45-6789` and `000123456789` are nowhere in either answer |
| 2 | The same member asks for each file's layout (`POST /v1/documents/layout`), then reads it whole and page 1 alone (`GET /v1/documents/layout/{fileId}`, `?page=1`), and the reading the layout made (`?ocr=off`) | 200 each; the invoice's layout holds blocks, table cells and words; the three values are in none of them |
| 3 | A service token for North asks the routes of steps 1, 2 and 11 | 200 each; the phone and social security number are in every answer for the letter, the account number in every answer for the invoice |
| 4 | A member of South asks the same reading and layout routes, and page 1's image, for North's two file ids | 404 each time; no line of either file is in an answer |
| 5 | South uploads the same `clinic-letter.pdf` and reads it; North deletes its own letter (`DELETE /v1/files/{id}`) | South's file has its own id; after the delete North's id answers 404 and South's reading and layout still answer, masked |
| 6 | The member names `accountNumber` and `carrier` in a request of their own (`POST /v1/documents/extractions` with `fields`) and is refused; North saves a document type with those two fields and reads the invoice with it (`documentTypeId`); the member sends the record back as shown with only `carrier` changed (`POST /v1/documents/extractions/{id}/corrections`) | The request with `fields` answers 400 with one sentence saying to read the file with a saved document type. The correction answers 200; `carrier` is the new value; the member still reads the placeholder for `accountNumber`, and a service reads `000123456789`. The member's answer shows every quote as `••••`, and the service's shows them as printed |
| 7 | The member sends the placeholder alone as the new value of `accountNumber` | 400; a service still reads `000123456789` |
| 7b | The member saves the record again with another `carrier`, loses the connection before the answer arrives and sends the same save again; documents-service then starts again and both ask for the read | The second save answers 200. After the start the member reads what it read before: the new `carrier`, the placeholder and no quote. A service reads `000123456789` |
| 8 | North chooses a failed read when the model gives no answer (`extractAfterRetry`: fail), then reads the letter with a saved document type; the model declines in words that quote `Next visit in March` | The read is failed with the code `reply_declined` and the sentence "The model declined to read this file."; the quote is in no answer, for the member or for a service |

| 9 | In the console, the member opens the Text tab of each file (`/data/files/{id}/text`) at 1440 and at 390 wide | The letter shows `Next visit in March`, `[phone]` and `[SSN]`; the invoice shows `Account number` and `[account]`; none of the three values is on the page, and the page does not scroll sideways |
| 10 | The member lets the model propose the invoice's fields (`POST /v1/documents/extractions`, `read: propose`) and opens the file's Fields tab (`/data/files/{id}/fields`), then the file's own page (`/data/files/{id}`), each at 1440 and at 390 wide | The read's answer holds no fields for the member (`valuesHidden`). The tab shows one empty state: "Values are hidden for you", a sentence saying the team hides personal data and this read has no document type to say which fields hold it, and Extract. It lists no field, and has no input, no document type name and no Save as document type; it does not say that no fields were read; none of the model's words, the carrier's name or the three values is in it; the page does not scroll sideways. The list of fields beside the file on its own page shows the same empty state, and does not say that no fields were read |
| 11 | On api, after step 2, the member asks for page 1 of each reading alone (`GET /v1/documents/readings/{fileId}?page=1`) | 200 each, with one page that reads as it does in the whole file: the letter's sentence and the invoice's carrier are there, the three values are not |
| 12 | On api, after step 3, North's admin makes an API key that may read and write (`POST /v1/api-keys`); the key, then a signed-in member of North, ask the same routes of a documents-service with platform sign-in | The key: 403 each time, with no line of either file. The member: 200 each, with the three values in no answer |

Step 3 uses a service token. An API key holds no documents permission (`KEY_GRANTS` in
`packages/ops_access/src/ops_access/check.py`), so step 12 shows it reading none of these routes. Masking asks only
whether the reader is a person, so a key would read as a service does if one is ever given that permission.

Step 8 covers a failed read. A failed test run of a document type keeps a code and fixed words by the same rule;
`services/documents-service/tests/test_type_hidden_counts.py` proves that, and
`services/documents-service/tests/test_extraction_error_codes.py` proves what a failed read stores.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `documents-service/scripts/test-uc-1320-api.py` | passing |
| ui | `documents-service/scripts/test-uc-1320-ui.mjs` | passing, at 1440 and at 390 wide |

## Non-vacuous check

Step 2: the invoice's layout must hold blocks, table cells and words, and the account number must be in none of
them. An empty layout fails the step, and so does a layout that masks the block's text but leaves the number in a cell
or a word. Step 3 guards the other side: the same routes must hand a service all three values, so masking for
everyone fails it. Step 6 is a refusal's pair: the placeholder beside a real change saves (200), and step 7's
placeholder alone is refused (400). Step 10: the read must come back done with
`valuesHidden` and nothing beyond its envelope, and both the Fields tab and the list beside the file must draw the
"Values are hidden for you" state, so a blank page, a page that shows no read, or one that says no fields were read
fails it.

## To see it red

Each change is in `services/documents-service/src/ops_documents/` unless its row names another file. Make one, run the use case, and put it back.

| Change | Step that fails |
|---|---|
| In `app.py`, `get_reading` answers `answer` without the call to `masked_reading` | 1 (and 2 and 5, which read the same route) |
| In `app.py`, `get_reading` calls `masked_reading` only when no `page` is asked for | 11 and 12 |
| In `check.py` of `ops_access`, `KEY_GRANTS` lets a key view and run documents | 12 |
| In `app.py`, `compute_layout` answers without `masked_layout` | 2 and 9: the Text tab draws the layout |
| In `app.py`, a layout route answers without `masked_layout`; or in `masking.py`, `masked_layout` leaves each word's text as read | 2 |
| In `extraction.py`, `sees_masked` masks for every caller (the test on the caller being a person is dropped) | 3 |
| In `masking.py`, `MARKS` shows a citation's quote (`show` in place of `text`) | 6 |
| In `extraction.py`, `correct_many` no longer leaves out an untouched placeholder (the call to `_without_untouched`), so the record sent back as shown is refused | 6 |
| In the console's `apps/console/src/components/files/file-reads.tsx`, the check of the read's `valuesHidden` is dropped in `FileFields`, so the tab draws the proposed read or says no fields were read; or the same check is dropped in `FileFieldList`, so the list beside the file says no fields were read | 10 |
