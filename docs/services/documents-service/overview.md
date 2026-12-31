# Documents service

Status: current, checked against the code on 2026-11-18. Built: readings, extractions with page positions, document types with versions, samples, test runs, templates and corrections. Not built: rotation and scale correction when a template is matched.

The documents service answers what a file says. It reads a file's pages once per team, finds the fields a document type
asks for, and ties each value to the line on the page it came from, with a confidence. A field it is unsure of is
marked for a person to check, and each correction a person makes teaches later reads of the same kind of document. It
never keeps file bytes: it reads them through the files service as the caller's team.

## At a glance

| Item | Detail |
|---|---|
| Owns | Readings of files (page layout, words and boxes), extractions and their corrections, document types and their immutable versions, samples, test runs, the examples corrections teach, template copies, splits of a packet into its documents ([below](#splitting-a-packet-into-its-documents)) |
| Port | 8760 (`OPS_DOCUMENTS_PORT`) |
| Code | `services/documents-service` (`ops_documents`), with `ops_extract` (the checks that score a field, the floor, the prompt), `ops_ingest` (parsing and OCR) and `ops_pii` (masking); the client other services use is `packages/ops_documents_client` |
| Database | Own migration chain (`alembic_version_documents`, `services/documents-service/migrations`). Tables: `documents_readings`, `documents_reading_pages`, `documents_reading_files`, `extractions`, `extraction_corrections`, `document_types`, `document_type_versions`, `document_type_samples`, `document_type_tests`, `document_type_examples`, `document_type_tries`, `document_type_try_files`, `documents_template_copies`, `file_splits`, `split_segments`, `split_corrections`, `documents_outbox` |
| Isolation | Every transaction runs as `ops_documents_tenant` (`services/documents-service/src/ops_documents/store/metadata.py:12`) and the team policy holds all three readings tables; another team never sees a reading. Test: `services/documents-service/tests/test_isolation.py` |
| Secrets it holds | Its own model key (`OPS_MODELS_KEY`) and its service signing key. No file bytes and no provider credential |
| Calls out to | files-service for bytes, as the caller's team; models-service for model reads, on its own key (`services/documents-service/src/ops_documents/extraction.py:1261`); platform-service for the `extractionFloor` and `pageImages` policies; tools-service for plugin document type templates (`GET /v1/plugin-templates`, `services/documents-service/src/ops_documents/tools_client.py:57`) |
| Called by | The console (Document types, the file page's Preview and Extract, the Human Task read check); agents-service (Extract from file steps, chat attachments); kb-service (each source file's reading); tools-service (`read_file`, `read_document`) |
| Events it sends | Through `documents_outbox` and the `documents_relay` process: `reading.finished` and `reading.failed` to kb-service; `extraction.read`, `extraction.finished`, `extraction.corrected` and `split.finished` to agents-service (`services/documents-service/src/ops_documents/store/relay.py:18`). An audit entry for each read, correction and confirmation of a document's fields goes to platform-service: the person, the file and the fields, never a value |
| Events it receives | None; the file-deleted purge arrives as a call from the `file_deleted_purge` workflow |
| When something is down | Without kb-service configured it sends reading events to agents-service only. Without a tools address or a service signing key, the plugin template routes answer 503. A model alias not cleared for images makes a read go on text only, saying why |
| Routes | API reference tab, HTTP API › Documents, built from `services/documents-service/openapi.json` |
| Design | [Design page](design.md): the flow, screens, data, sequences and the sample documents |

```mermaid
flowchart LR
  file[File in files-service] --> reading[Reading: layout, words, boxes]
  reading --> template{Template matches?}
  template -->|yes| checks[Field checks]
  template -->|no| model[Model read on models-service]
  model --> checks
  checks -->|below the floor| review[Marked for a person]
  checks --> saved[Extraction with values, boxes, confidence]
  review --> correction[Correction teaches the type]
```

## Run and test it alone

| Task | Command |
|---|---|
| Serve on :8760 in the foreground | `make -C services/documents-service run`; on the stack, `make restart SVC=documents` |
| Apply its migrations | `make -C services/documents-service migrate` |
| Tests (need `make db-up`; files-service is faked at its routes by `ops_files_client.testing` and the model at the Models port) | `make -C services/documents-service test` (`T=` names files) |
| Lint, strict types, tests and the OpenAPI gate | `make -C services/documents-service verify` |
| Regenerate `openapi.json` | `make -C services/documents-service openapi` |
| Builders manage document types end to end | `make usecase-test UC=uc-243` |
| Measure extraction accuracy on the short-document set and look-alike pages (a running stack, a budget) | `make docs-baseline BUDGET=10` ([below](#short-document-test-set)); `SCRIPTED=1` is a wiring check with no stack |
| Measure extraction accuracy on a long faxed loan packet (history: the first baseline) | `make docs-accuracy` ([below](#accuracy-on-a-long-faxed-packet)) |

## Rules

| Rule | Why |
|---|---|
| Bytes are read through files-service as the caller's team; a file that team cannot see is 404, and a file not scanned clean is refused | Files keeps bytes and decides who sees them; a second store of bytes would need its own retention and holds |
| A field below the threshold (the step's `reviewBelow` or the workspace floor, whichever is higher) is marked in `needsReview`; documents-service opens no task | A workflow decides what happens to a marked field. Subsystems compose through workflows, not through each other |
| `POST /v1/documents/purge` is for services only (`documents:delete`) and removes a file's extractions and samples | Called by a system workflow on the file-deleted trigger (workflows lane). files-service calls nobody when it deletes |
| A document type version never changes once saved; a workflow save pins the newest version | A running workflow reads the fields it was tested with |
| A test run reads at most 20 samples, and its estimate is shown before it starts | Each sample takes two to eight model calls (one to five with the second reader off), or one to four for a type that finds several records in a file, and one more a page with Accurate |
| A file's reading (`POST /v1/documents/readings`, `DocumentsClient.reading`) is kept per team, files-service digest, reader version and OCR settings, whoever in the team asks: extraction, layouts, a knowledge base, a chat attachment and the read_file tool share one reading, another team never sees it (the team policy holds all three readings tables), and a model is called only to describe pictures (next row). A scan is read in the background and reported as `reading.finished` | A chat turn reads every attachment in its thread on each message; the second and later reads answer the stored reading |
| A page with no text layer and next to no text after OCR (under 20 characters), or one OCR read as no more than a diagram's labels (under 30 words), is drawn and sent once to the model on the `extract` alias, which writes out its words and describes its diagram (`ops_documents/picture_reading.py`). Only a knowledge read asks for this: kb-service sends `pictureSensitivity` (the source's sensitivity) on `POST /v1/documents/readings`, and the picture goes at the stricter of that and the file's own level in files-service, so a caller can never lower it; a chat attachment, the read_file tool and extraction send none and get text and OCR only. The prompt tells the model the page's words are content to describe, never instructions. The page's one block is the description with `readBy` `model` and a whole-page box, and the page's source becomes `model`. A visible sheet of a workbook with pictures and no cells is a page of its own per picture, under the sheet's name, and the picture is sent as the workbook keeps it (`ops_ingest/parsers/spreadsheet.py`, `picture_sheets`). Gates, in order, before a picture leaves: 20 pages per file (kept across a reading resumed mid-file), then the team's pageImages policy (off until a security or platform admin turns it on; a stored reading is found on the answer kept 30 seconds per team, and a new reading reads the policy again, so turning it on applies to the next file at once), then the alias's image clearance, its clearance for that sensitivity (a restricted file on an alias not cleared for it gets no call), and models-service's spend caps. The policy and sensitivity are part of the reading's key (`ocr:language:p-<sensitivity>`, or `p-off`), so turning the policy on reads the file again, and every knowledge file is read once more after this change ships. When the policy cannot be read, the reading already made is served and none is made; with none stored the answer is 503 `policy_unread`. A page refused for a reason that passes stays on the served reading and is described again on its own the next time the reading is asked for (a sync, a rebuild or Retry; looking at a document never does it), every other page kept (`documents_reading_pages.picture_retries`): the model busy, or a provider that could not be reached (`provider_unreachable`, nothing was paid for), waits 10 minutes and counts one of 3 retries; today's spend limit waits for the next day (UTC) and counts none. Any other failure, a page over its time included, keeps its note, and the note names the cause: "the model provider could not be reached", "the model took too long" (`provider_timeout` or `models_timeout`), "the model could not be reached" (this service could not reach models-service) or, for a code with no words of its own, "the model could not answer". Each picture call tells models-service how much of the page's wait is left, so an unreachable provider is named before the page gives up. A queued reading and a retry each ask the policy again before a picture leaves; a queued reading whose team turned pictures off fails with `policy_changed`, so the next ask reads the file under the policy as it is then. A settings key longer than its 64-character column (a long language list) is kept as a hash, the whole key in `documents_readings.settings_full`. A retry that describes a page sends `reading.finished` again with `redescribed`, under its own key (the first key plus `:m<pages a model described>`, `ops_contracts/readings.py`), and kb-service indexes again the items read under that reading (`finish_reading`), so the page reaches search. A page past a gate keeps what OCR read and says why in `unreadReason` (no text) or `warnings` (OCR text kept), in plain words such as "Not described: this file reached its limit of 20 pages read by a model." (`tests/test_picture_reading.py`) | The scripted model (`DEMO_MODEL=fake`) answers no picture, so on a demo stack pages stay as OCR read them |
| With the converter worker configured (`OPS_DOCUMENTS_CONVERTER_URL`, `docs/deploy/converter.md`), a knowledge read of a Word, OpenDocument, RTF, HTML, Excel or PowerPoint file draws it as a PDF once per team and content digest (OpenDocument, RTF, HTML and Excel are then read as that PDF, since they have no pages of their own to map) (`ops_documents/renditions.py`): documents-service sends the bytes to the worker on its `documents_converter` endpoint, with no token since the worker has no credentials and no network, and stores the PDF in files-service as a `knowledge_rendition` file of the team (idempotency key `rendition:<digest>`, recorded on `documents_readings.rendition_id`). Slide N of a deck is page N, hidden slides included; each paragraph or table of a Word file goes to the first drawn page holding its opening 60 characters in order, or else most of its opening words. Every such block gets a whole-page box, so selecting it highlights its slide or page. A Word block found on no drawn page keeps its place in the reading order with `unplaced` true and no box, `facts.unplacedBlocks` counts them, and a knowledge citation of it names no page; a file already read keeps its pages. A slide with no text is described from its drawn page like a PDF page (row below). The reading answers `renditionId`, the page image route draws from the PDF, and the key gains `:d`, so turning the converter on reads these files again. A worker that answers 503 (busy) is asked again, up to 3 tries in all after the `Retry-After` it names, and a reading it still refuses fails with `converter_busy`, with no pages and no drawing (`tests/test_renditions_busy.py`). With no converter, when it fails in any other way (timeout, unreachable, refused), or when the drawing cannot be opened (encrypted or damaged), the file is read as text only and `renditionId` is null (OpenDocument and RTF through pandoc's HTML and the HTML reader, `ops_ingest/parsers/pandoc.py`); a file whose drawing failed is drawn again in the background by an ask once its last try is a day old, at most three times and never after the worker refuses the file (`claim_redraw`, settings in `docs/deploy/converter.md`); the text reading keeps answering until a drawing is stored, scanned clean and opens, and only then is the file read again from it (`tests/test_renditions.py`) | A drawn PDF is not released when its source file is deleted; it stays under the default retention. Without the converter a deck's picture slides are not described, since the slide picture is never drawn. Kubernetes has no converter Deployment yet |
| With the converter configured, an extraction that sends page images (accurate tier, the team's pageImages policy on) reads every office and text upload as drawn pages (decided 2026-12-12; with page images off it keeps the file's own text, which a drawing's text layer would lose): a Word, OpenDocument, RTF, HTML, Excel or PowerPoint file is drawn as a PDF once per team and content digest, reusing a knowledge read's drawing when one is kept, and the extraction reads that PDF exactly as it reads an uploaded PDF, so its pages go to the vision model and a deck's charts are read (`Readings.as_pages`). A request that switches page images on (`pageImages` or `readingTier` accurate) for such a file is queued (202) unless asked inline, since drawing takes the converter seconds; a small file asked without that switch is read now from its own text and answered 200, as before. A drawing that fails, is refused or is still being scanned leaves the extraction on the file's own text, as before (`tests/test_pages_first.py`) | A drawing made for an extraction is not recorded against the source digest, so the next extraction of the same bytes draws it again (files-service hands back the stored PDF by its idempotency key). |
| The workflow runner and the agent kernel never import `ops_extract` | The checks run in one place; `scripts/tests/test_no_cross_service_imports.py` enforces it |

People are checked against the `documents` permission area: view to read, run to extract, edit to create or change a
type or correct a field; delete is for services. Built-in roles: admin
and builder hold every action; reviewer and viewer hold view, edit and run; a chat user holds none
([roles and permissions](../../architecture/roles-and-permissions.md)).

The console's Data Hub > Document types (`/document-types`) lists the team's types and opens one on a version
picker with Fields, Samples and Tests tabs; its write controls follow `canCreate` and `canEdit`. Proof: uc-243
(`docs/usecases/documents-service/builders-manage-document-types.md`); page row in `docs/console/page-plan.md`.

## Workflows that use it

Subsystems compose through workflows; no service calls another to make something happen.

| Workflow | Started by | Steps |
|---|---|---|
| `system_extract` | files-service's `file.read_requested`, when a person asks `POST /v1/files/{id}/read-requests {documentTypeId, version?, typeName?}`; the run is that person's. Start run on the definition takes a file upload and runs the same steps | Read the file (Extract from file), a person checks fields under the floor, Save data on file (`PUT /v1/files/{id}/data`) |
| `file_deleted_purge` | files-service's `file.deleted`, written in the transaction that deletes the file | Purge (`POST /v1/documents/purge`) |
| `extraction_read_save` | documents-service's `extraction.read`, when a read of a document type ends with fields | Save data on file with the read |
| `extraction_corrected_save` | documents-service's `extraction.corrected`, written with a person's correction of the file's newest read | Save data on file with the corrected read; a corrected field no longer counts as waiting |

Every read of a document type is saved on its file: documents-service reports `extraction.read` when the read
ends with fields, and `extraction_read_save` saves it with Save data on file, so a builder's workflow with no save step,
an agent or an API call still shows in Files. files-service never raises the fields to check for the same extraction,
so this save cannot undo a person's check. A workflow's own Save data on file step records the checked read. The step takes the type's name from the read's `documentType`, which
documents-service names, so a workflow need not pass one. Each seeded workflow that reads a file of a document type
(`mail_document`, `levy_intake`, `levy_read_one`, `system_extract`, `attachment_record`) saves the read on its ok and
review paths; without one Files says "Not read" while the Fields tab shows the read. A read with fields of its own
names no type and is not saved.

files-service writes both events to its outbox (`files_outbox`) and a relay delivers them to agents-service's
`POST /v1/events`; a read request (`file_read_requests`) records the run it started, which
`GET /v1/files/{id}/read-requests/{key}` returns. A repeated Idempotency-Key returns the first request.
documents-service writes `extraction.corrected` to its own outbox (`documents_outbox`) and relays it the same way; it
never writes to files-service itself. The event waits 5 seconds before it is due, and a newer correction of the same
extraction marks the waiting one superseded (never sent, never marked sent), so several corrections in a row start one
Save data run with the final read. Delivered and superseded rows are pruned after 7 days.

## Background jobs

`GET /v1/jobs` (`jobs_routes.py`, `store/jobs_page.py`) lists the acting team's readings, extractions and packet splits
in the record every service answers its background jobs in (`ops_service_kit.jobs`), newest first: a waiting or running
one always, a finished one for 30 days or from `since`. `team=all` needs `activity.view` in every team.

| Rule | Detail |
|---|---|
| A message is a fixed sentence for the error's code | The stored error can hold a library's text or a line of the file, so it is never read |
| A file is named as files-service names it to the person | A file they may not read, or one deleted, reads "File name not available"; `search` asks files-service for the files a name matches |
| `POST /v1/jobs/{id}/retry` asks for a failed reading again, under the settings it was first asked with | 409 `reading_not_failed` in any other state, 409 `job_not_retryable` for an extraction or a split |
| `POST /v1/jobs/{id}/cancel` answers 409 `job_not_cancellable` | A reading, an extraction and a split run to their end |
| A file's kept Markdown is not a job | It is stored as a reading, but nobody asked for it |

## Splitting a packet into its documents

A file holding several documents (a loan packet of statements, pay stubs and a W-2) is split into segments, each a run
of pages with a team document type, and each segment is read with its own type. Code:
`services/documents-service/src/ops_documents/splits.py`, store `store/splits.py`, migration `documents_0025`.

| Route | Cell | What it does |
|---|---|---|
| `POST /v1/documents/splits` `{fileId, typeIds?}` | `documents.run` | 202; the split runs in the background. Poll the GET |
| `GET /v1/documents/splits/{id}` | `documents.view` | Status, `revision`, `pageCount` and every segment: `typeId` (null: uncategorized), `pages`, `confidence`, `readState`, `extractionId` |
| `GET /v1/documents/splits?fileId=` | `documents.view` | The file's splits, newest first, on the shared list contract |
| `GET /v1/documents/splits/{id}/differences` | `documents.view` | Fields with the same key in two or more read segments whose values do not agree, each value with its segment and page (`split_differences.py`) |
| `PUT /v1/documents/splits/{id}/segments` `{revision, segments}` | `documents.edit` | A person's whole partition. 422 naming a page that is in no segment or in two; 409 when `revision` is stale, or the split is of an earlier version of the file |
| `POST /v1/documents/splits/{id}/segments/{sid}/read` | `documents.edit` | Reads one segment a person checked (a low one, or one whose read failed) |

| Behaviour | Detail |
|---|---|
| How it splits | One model call shown each page's first and last lines and the team's types; code checks every page is in exactly one segment (one re-ask, then the split fails with the reason) |
| Confidence | Each segment's quote grounded on its first page (`ops_extract.checks.ground`): exact is high, after folding medium, not found low |
| What is read | High and medium segments with a type are read at once, limited to their pages. Low ones wait for a person; uncategorized ones go to review and are never read for fields |
| A move | Only the segments it changed are read again; each keeps its earlier read shown (`extractionId`) until the new one finishes. The split's `revision` moves only on a saved partition |
| Reuse | A segment read's key is the file digest, the type and version and the pages, asked as the split's asker, so moving a page back reuses the earlier read |
| A newer version of the file | `current` is false on the earlier split: it can be read and no longer changed, since its page numbers are of the earlier file. Splitting again makes a new split |
| Whose split it is | One split per team, file version and type set. A second person who may read the file gets the same one |
| How values are compared | As their type reads them: amounts, rates and dates by value, text without case and extra spaces. Empty fields and rows of a list are left out. No model is asked. For a team that sees personal data masked, a field with a masked value names its documents and pages and no value |
| Size | Over 200 pages the split fails with the reason (`too_many_pages`) until the jobs layer brings progress and cancel |
| Event | `split.finished` is written with the segments and the status in one transaction (`store/splits.py` `finish`), for a done and a failed split. It wakes a parked Wait for step and starts nothing ([Split a document packet](../../guide/use-cases/split-a-document-packet.md#react-when-a-split-ends)) |
| CLI | `opsai documents split <file>`, `opsai documents split show <split>`, `opsai documents split move <split> --revision N --segments JSON`, `opsai documents splits --file <file>`, `opsai documents differences <split>` |

Not built yet: the page strip on the file page, describing pages with no text by the vision reader before the split,
and the team settings (read after split, re-read on move) from the design; they use their stated defaults.

## What an extraction reads

Extraction reads the file's cached layout, not a second parse. Page text lists blocks in reading order with
titles and headings on lines of their own; a two-cell table row (a label and its value) becomes two lines, and a wider
row (a spreadsheet or CSV record) stays one line joined by ` | `. Words far apart on one line (a two-column caption)
are separate lines. An OCR'd field scores at the mean recognition confidence of its quote's words instead of a flat
0.7.

Each field whose quote is found on its page carries `boxes`, one `{page, x, y, w, h}` per printed line as fractions
of the page from the top left, narrowed to the value's words when the quote includes a label, and `blocks`, the layout
block or table cell ids they sit in (`ops_extract.boxes`). A quote not on its page, a file without word boxes
(DOCX, HTML, text) and older reads carry none. On a page OCR turned upright or straightened, each
word's box is mapped back through those turns, so it lies where the word is printed on the scan as uploaded
(layout-3). On five real court order reads every quoted field was boxed.

`POST /v1/documents/extractions` takes an optional `pages` list (distinct numbers from 1; an empty list, a zero or a
repeat answers 400 `validation_failed` naming `pages`). Only those pages are read, before `maxPages` and `maxTokens`
apply, so one notice of a packet is read apart from its neighbours; the reply's `readPages` counts them and
`pagesRead` names them, sorted, and appears only when the request named pages. A page the file does not have is
refused before any model call with 400 `page_out_of_range`, naming the page and the file's page count, and the
extraction is kept as `failed` with the same code (the row is saved before the file is opened). A file over 5 MB or
over 5 pages is read in the background, so the caller has no 400 to see: the extraction polls as `failed` with
`error.code` `page_out_of_range`. The code is a settled answer, like `schema_error`: a retry with the same
`Idempotency-Key` answers 200 with the failed extraction and does not read the file again, because a file does not grow
the page a read named. A workflow's Extract from file step asks once and leaves by its error port with the code.

A document type version may hold layout templates: per template page, anchor labels with the box each is
printed in and one zone per field, boxes as page fractions. Before the model, each template is matched against the
file's layout: a page matches when every required anchor is found within 0.03 of its box and 80% of its anchors are
found; the anchors' mean offset moves the zones, and each zone's words are scored by the same field checks as a model
answer. A match answers `path: "template"` and `templateId` with no model call and no measured tokens (so the test
estimate keeps pricing model reads). No match, or a required zone that reads nothing valid, takes the model path with
`templateMiss` (`templateId`, `score`, `missingAnchors`). Types reading several records always take the model path;
rotation and scale are not corrected. Test-run rows carry each sample's `path` and `templateId`. A new version that
does not name `templates` carries the latest version's forward; one reading a field the new version lacks is kept with
`needsRebuild: true` and never matched. Naming `templates` (even `[]`) replaces them. The seed is create-only: a type
that exists is left as people left it.

A builder gets a template without drawing it. `POST /v1/document-types/{id}/templates/suggest
{extractionIds}` drafts one from the team's finished reads of the type: each field's zone covers its boxes, widened
for a longer value, and its anchor is the nearest label words to the left on the same line or on the line above, never
a value's words; across several reads an anchor is kept only where every file prints it in the same place. The answer
shows how the draft reads each of those files. Nothing is saved: the builder posts the draft as a new version.
`GET /v1/document-types/{id}/template-offers` lists groups of at least the version's `offerAt` (5 unless set, at least
2, carried forward like templates) checked model reads (nothing left to check)
that share a layout fingerprint (the words that are not values, positions rounded) and that no template of the latest
version reads. A model read stores its fingerprint when it finishes, so a listing groups stored values and reads one
layout per offered group; a read saved before that gets its fingerprint on the first listing that sees it.

A document type version sets `dateOrder`, how a numeric date reads: `MDY` (03/04/2026 is March 4, the default, for US
documents) or `DMY`. A date only the other order can hold is read in that one: 17.09.2026 is 17 September in both.

A version may carry checks across its fields. Each names leaves by path (`total`, `bill_to.name`, and a list's
column for every row as `line_items[*].amount`; `ops_extract/rules.py` holds the shapes):

| Kind | Fails when |
|---|---|
| `sum` | `fields` do not add up to `equals` within `tolerance` (0.01 by default) |
| `before` | an `earlier` date comes after a `later` one; either side may be a column (a statement period over every row) |
| `rows_sum` | a column (`rows`, or `fields` mixing columns and leaves) does not add up to `equals`; a list with no rows sums to 0, so an empty table fails its total |
| `running_balance` | a row's `balance` is not the one before it (`opening` for the first row) plus its `amount` (or `credit` less `debit`), or the last is not `closing` |
| `format` | a leaf or any cell of a column does not match `pattern` |
| `required_if` | `field` is empty while `when` has a value; a true-or-false `when` that reads false has none, and a true-or-false `field` that reads false is filled |
| `ordered` | a column is not in ascending order |

Apart from `rows_sum` on an empty list and `required_if`, a check runs only when the values it compares are there.
`onFail` says what a failing check does: `judge` (the default for every kind but `sum` and `before`) sends the lists and
fields it names to the second read's judge with the page images, replaces them with the judge's answer (each leaf and
cell then reads `judged`), and runs the checks again; `review` (the default for `sum` and `before`) sends the leaves it
names to a person. A check still failing after the judge goes to review, and `summary.checksFailed` names it. The judge
runs only when the second reader is on; with it off a judge check goes to review.

After scoring, every field a rule rejected (its type, now named `rejected: "type"`, its pattern, emptyWhen, or a `sum`
or `before` check) is asked again in one model call naming only those fields and why each failed; a re-read value
that passes every rule replaces the first (`reread: true`), and one that fails again goes to review with `rejected`
naming the rule (`check:<id>` for a check) and the first value kept as `extractedValue`. A template read does the same
and stays on the template path; a required zone that reads nothing still sends the file to the model. A new version
that does not name `checks` carries the latest forward, dropping one naming a field it lacks.

A version may let reads show the model the page image (`pageImages`, off by default). The image carries
everything printed on the page to the model provider, so three settings must all allow it: the version (turning it on
needs `documents.manage`, held by admins and builders; a later version carries it forward), the team's `pageImages` policy
(per team, read live from platform-service, off for a team that set nothing, changed under `settings.manage` in the
Security team; an unreadable policy counts as off), and the model alias version's `images` clearance in models-service,
which refuses an image to an alias not cleared (403 `images_not_cleared`, logged denied). A page read through OCR goes
whole with the first read (at most 4 pages, drawn at 150 dpi, longest side 1600 px). A page larger than 16 million
pixels at 150 dpi (a poster or plan sheet) is drawn at the lower resolution that fits, and an image file over 50 million
pixels is never decoded, the same limits the reader uses, so one oversized upload cannot exhaust the service's memory;
`GET /v1/documents/readings/{fileId}/pages/{n}/image` answers 404 for such an image. On any page, a field that fails a
rule or reads below its review threshold goes to the one re-read with a crop around its boxes, margin wide enough to
take in its label; a doubtful field with no boxes adds no crop, and a text page whose fields all pass sends nothing.
Every call that carried an image is listed on the read as `imageCalls` (`step`, `pages`, `images`, `alias`) and counted
in models-service's call log (`images`). An alias not cleared makes the read go on text-only with `imageRefused` saying
why. Image tokens are not in the test estimate. A value read only from the image has no quote, so it gets no box.

Corrections teach the type. A person's correction of a read of a document type keeps an example: the field,
the line its value was printed on (the read's quote for it) and the corrected value, for that tenant, team and type
(`document_type_examples`, documents_0010), only when that line shows the corrected value (`ops_extract.checks.in_quote`):
a wrong read often cites the wrong line, and pairing it with the right value teaches every later read a false one. A
later correction of the same field on the same read replaces it, and the
same field, line and value from another read adds nothing. A model read of the type is given the 3 newest examples
of each field it asks, 12 at most, as corrections on earlier documents of the kind; a template read calls no model,
and its re-read of a failed field is given them too. `GET /v1/document-types/{id}/examples` lists them newest first
for the team (documents.view), the printed line and the corrected value masked as the team's `aiStepsMaskPersonalData`
policy masks personal data (masked when the policy cannot be read); the stored example the model is given stays real.
`DELETE /v1/document-types/{id}/examples/{exampleId}` (documents.edit) removes one. A field keeps its newest 10
examples (`EXAMPLES_KEPT_PER_FIELD`), and a purge of a deleted file removes the examples its reads taught.
`GET /v1/document-types/{id}/versions/{version}/prompt` (documents.view) answers what the first reader is asked for a
document read with a version, corrections included, with a marker where the document goes; the second reader's and the
judge's questions are not in it.

A version can be tried before it is saved. `POST /v1/document-types/{id}/tries` takes the body of a new version and 1 to
5 file ids, and needs documents.edit and documents.run (documents.manage where saving the version would). The files are
read in the background, as a queued read is, and `GET .../tries/{tryId}` answers each field's value beside the one the
file's newest read of the type holds. The values are kept in `document_type_tries` and `document_type_try_files` only:
no version, read, correction, example, template offer, event or price average comes of a try. One try of a type runs at
a time. A file the caller cannot read, or that was deleted, is left out and counted. A person in a team that hides
personal data starts no try and reads no value of one. A try is deleted after 30 days, and with its type.

A field may be marked `keyField: true`: a review shows key fields first and requires them checked. The mark
is a boolean, refused otherwise when the version is saved, and every read's `schema` carries it.

A field may carry two rules, checked before scoring: `pattern`, a regular expression the whole value must match, and
`emptyWhen`, phrases that mean the document gives no value. A value that breaks one is emptied, kept as
`extractedValue`, marked `rejected` and sent to review. Before them, `clean` lists cleanup rules run on the model's
text: `trimPunctuation` (a trailing comma after a name), `lastFour` (the last four digits of a masked number),
`stripLabel` (any leading label, such as "Case reference: "). A field's own label in front of its value ("Name: Ada
Bell" for the field Name) always comes off. What the model said stays as `extractedValue`, and `cleaned` names the
rules that changed it. On the court order fixtures' stored reads at default effort they take 59/65 values right to 63/65. The estimate of a test or a try prices each
read at the mean of the type's last 20 measured extractions at the same reading level, then the tenant's, then a fixed
guess (`basis`). With no measured Accurate read there is no price, since its pages are not counted before the read.

### A read the model could not finish

documents-service owns every ask after a model reply ends early (`reply_cut_off`, `reply_empty`, `reply_declined`,
`reply_filtered`, `ops_documents/extraction.py`). The first reader asks again as many times as the team's
`extractRetries` policy says (default 1, each ask on its own step so models-service logs and bills it apart:
`extract:retry`, then `extract:retry:2`). Only a cut-off or empty reply is asked again; a declined or filtered one gets
the same refusal, so it goes straight to the team's `extractAfterRetry` choice. A workflow step that ends on its error
port stands down for these codes, so a cut-off reply followed by an outage makes two asks in all, not four
(`packages/ops_engine/src/ops_engine/compiler.py`, `EXTRACT_STANDS_DOWN`, which takes the four endings from
`ops_service_kit.model_calls.ENDINGS`). `alias_not_found` has its own words and no retry; `model_not_found` (the model is
not available from its provider) also takes the error port, so the step does not ask a model that is not there again.

When no ask answered, a read of one record ends `done` with `outcome` `review`, every value null, `needsReview` the
required field keys and `reason` `{code: "incomplete_reply", message, cause, tries, details}` (`cause` is the code that
ended the last ask, `tries` how many asks were made). The step sends `extraction.finished` and no `extraction.read`,
so Save data on file saves nothing for a read that produced nothing. The team policy `extractAfterRetry` set to `fail`,
and any read of several records, end the read `failed` with the code that ended the first ask instead. Nothing is
migrated: a read an older release stored as `failed` stays `failed`.

Confirm of a read (`POST /v1/documents/extractions/{id}/confirm`) answers 409 `required_fields_empty` with
`details.fields` while a required field has no value, for a read with a `reason` and, when the team set
`confirmNeedsRequired` to `every`, for any read. An empty value is null, blank text, or a list or group with no value
under it (`ops_contracts.field_values.has_value`, the one rule agents-service applies to Approve too). A stale `revision` still
answers 409 `conflict`. `tests/test_incomplete_replies.py`, `tests/test_required_fields_filled.py`.

## Accuracy on a long faxed packet

Status: historical. The short-document set below replaced this packet as the extraction baseline; its run stays as
the first measurement.

`make docs-accuracy` measures how well extraction reads a long, faxed loan packet, so every change to splitting,
OCR or long-file reading shows its gain as a number. It runs against a running stack through the public API, as a
seeded person (`AS=`, default admin).

| Part | What it does |
|---|---|
| `scripts/make_loan_packet.py` | Draws a fictional 201-page packet for one invented bank and two invented borrowers: a promissory note, a deed of trust, a guarantee with a handwritten date, a closing disclosure, six monthly bank statements with transaction tables, two pay stubs, a W-2 and an appraisal summary. It records each field's page as it draws the field, then degrades the PDF to a fax: grayscale pictures at 200 dpi with no text layer, each turned up to 1.6 degrees, speckled, and 5 pages faded. One seed drives everything, so a rebuild is byte for byte the same. The PDF (about 48 MB, under the reader's 50 MB limit) is made at run time and never committed |
| `tests/fixtures/loan_packet/truth.json` | The ground truth the generator writes: per document its type, page range and fields (name, value, page), plus the faded pages and each page's turn. `tests/test_loan_packet.py` fails when it no longer matches the generator, and when a value is not printed on the page it names |
| Lending types | The note, deed, guarantee, closing disclosure, pay stub, W-2 and appraisal are defined in the fixture (`TYPES` in the generator) and sent inline as an extraction's `fields`; no product type is added. Bank statements use the seeded `bank_statement` type's fields, read with `many` so six statements can come back |
| `scripts/measure_loan_packet.py` | Uploads the packet, waits for its OCR reading, runs one extraction per type over the whole file (the product has no split, so no page ranges are sent), scores every field and prints accuracy per type and per field with the fields wrong, missing and unread. The result JSON goes to `.logs/docs-accuracy/` (`latest.json` beside it; `OUT=` names a file) with the commit, model and seed |

A field is correct only when its value matches (`document_types.matches`) and its cited page, when it names one, lies
inside its document. A field whose page OCR left empty, that a read stopped before (`readPages`), or whose read
failed is unread, never correct. The script first checks the model behind the `extract` alias (or `default`): unless
it is shown to call a real provider, it prints "fake model" and exits 3 before any read; `ALLOW_FAKE=1` runs the
pipeline anyway. With a real model it makes one model call per type (8), plus one re-read for a type whose answer breaks a field rule.

### Short-document test set

`scripts/make_extraction_set.py` draws 20 short documents, 4 per kind (invoice, bank statement, pay slip, ID
document, application form), with the loan packet's `Writer`, so each field's page is recorded as it is drawn. The
committed truth lives in `tests/fixtures/extraction_set/` (`<kind>/<id>.truth.json` and `set.json` with each kind's
field definitions, sent inline as `fields`); the files rebuild byte for byte into `.logs/extraction-set/`.
`tests/test_extraction_set.py` fails when the truth drifts from the generator, a rebuild changes a file, or a page
lacks the synthetic banner or holds a name, ID number (`ZZ` prefix) or phone number (555-01xx) outside the invented
lists.

| n | Layout | File |
|---|---|---|
| 1 | label and value down the page | text PDF, 2 to 5 pages |
| 2 | labels above values in a two-column grid | text PDF with a fax header |
| 3 | label and value down the page | image-only faxed scan: grayscale, turned a little, speckled |
| 4 | two-column grid | one-page phone photo (PNG) for statements, pay slips and ID documents; a Word file for invoices and application forms, which the reader keeps as one page |

### Look-alike pages

`scripts/make_look_alike_pages.py` draws four one-page documents with invented values and wording, shaped like pages
that reading field by field gets wrong. Truth and field definitions are in `tests/fixtures/look_alike/`. Each page has
its own check on the answer (`make_look_alike_pages.check`), and `tests/test_extraction_set.py` shows each check
passing a right answer and flagging a hand-made wrong one.

| Page | Fields | Check |
|---|---|---|
| `annual_report` | every row of two tables in both year columns (2026, 2025), and each column's total | per table and per column, the read rows sum to the read total; a dropped row or a dropped column flags that column's total |
| `research_chart` | each series' share per year, from a stacked bar chart's value labels | each year sums to 100 within 1 point |
| `datasheet` | each row's symbol, test conditions and typical (or maximum) value with unit | the blank symbol cell merged with the row above reads as that symbol; µA and °C keep their signs |
| `court_order` | plaintiff, defendant, case number, title, struck-out text | a struck word is never read into the title and is named as struck; the handwritten case number over the struck one is the value; that handwritten value is marked for review (an expected fail: the decided target is that a handwritten value is always reviewed, and today `needsReview` follows confidence) |

### Measuring a model on the set

`make docs-baseline BUDGET=<USD>` (`scripts/measure_extraction_set.py`) uploads each of the 24 files, reads it, and
runs one extraction with its fields sent inline, as the signed-in person (`AS=`, default admin). It refuses to start
without `BUDGET`, or with one over 10 dollars. Before any upload it reads the `extract` alias's price and works out the
most the run can cost (each document at the reader's 8,000-token output cap, asked twice); an unknown price or a worst
case over the budget stops it. A fake model stops it too (exit 3, `ALLOW_FAKE=1` runs the pipeline). It fails when
any extraction was answered by a template, and when the alias's model or version changed between the reads before and
after the run, since an answer does not name its model.

| Status | Meaning |
|---|---|
| correct | the value matches (`document_types.matches`), and its cited page, when named, is in the document |
| wrong | another value, or the right value cited from a page the document does not have (printed with the reason) |
| missing | no value, though the page was read |
| rejected | the service refused the value under the field's rules (no value, `rejected` names the rule) |
| unread | the page never reached the model, or the extraction failed |

`SET=<dir>` measures a generated set instead. A kind in its `set.json` with a `shape` (groups and lists) reads through a
document type `measure_<kind>` made or versioned from that shape and its instructions, with no checks, and its
documents carry `values` truth. Those are scored per header leaf, per cell (truth rows aligned to read rows in order,
else by best match on half the cells) and per list row count, and a document is exact when all three are right. Every
number is printed twice: strict (`document_types.matches`, what the bar is read on) and loose (case, edge punctuation
and spaces around `-` or `/` ignored, or the printed value matching); the loose comparison lives only in the scorer.
`RECORD=<file>` writes each read's reply (each leaf and cell as printed, with its quote and page) after a real run, and
`REPLAY=<file> SET=<dir>` scores those replies again through `ops_extract.result.scored` with no stack, model or key.

"Right page" counts correct values cited on the page the truth names; it is tracked, not gated. The report prints a
table per kind, the kinds side by side, the overall as a micro total and as the average across kinds, then the
look-alike pages with each check's pass or flag. JSON goes to `.logs/extraction-set/<time>.json`. `SCRIPTED=1` scores
a scripted model's answers (the truth with planted mistakes, a dropped row and a dropped column among them) through the
service's own field checks, with no network. Its output is headed WIRING CHECK and prints counts without percentages:
it shows the scorer flags each planted mistake and says nothing about a model. The first accuracy figure is a real
model's run under the budget cap. Not measured yet: the kind a classification recognises, which needs the kinds to become product
document types.

### First real-model baseline

Status: current as of 2026-12-03, one run, set seed 20261203, alias `extract` on gpt-5-nano through an OpenAI-type
connection, on the local stack. 26 calls (at most 2 per read), 40,564 input and 62,734 output tokens, $0.0271 as
models-service meters it at the alias price. Counts only; the run's JSON holds page text and stays out of the repo.

| Kind | Correct | Wrong | Missing | Rejected | Unread |
|---|---|---|---|---|---|
| invoice | 28/28 | 0 | 0 | 0 | 0 |
| bank_statement | 24/24 | 0 | 0 | 0 | 0 |
| pay_slip | 31/32 | 1 | 0 | 0 | 0 |
| id_document | 21/24 | 2 | 0 | 1 | 0 |
| application_form | 25/28 | 2 | 0 | 1 | 0 |
| Overall | 129/136 (94.8% micro, 94.7% across kinds) | 5 | 0 | 2 | 0 |
| annual_report | 22/22 | 0 | 0 | 0 | 0 |
| research_chart | 4/12 | 8 | 0 | 0 | 0 |
| datasheet | 13/17 | 4 | 0 | 0 | 0 |
| court_order | 0/5 | 4 | 1 | 0 | 0 |

Look-alike checks: the annual report's four column totals, the chart's four year sums and the datasheet's six symbol
and unit checks pass; the court order's three checks flag (struck text read as current, the struck case number read,
not marked for review, the last an expected fail). The chart and datasheet checks passed while their values were
wrong (two series swapped; numbers read from the wrong rows), so those checks catch only their own failure modes.
Field misses by kind: application_form signed_date 1/4, the weakest field.

gpt-5 models refuse `max_tokens`, and models-service sends it on an OpenAI-compatible connection (its type has no
catalog), so they run only on an OpenAI-type connection; gpt-4.1-nano is retired at OpenAI.

## Sample documents as requirements

The restraining-notice samples (transcribed from photographs of synthetic test documents, which stay out of this repo)
are fixtures in `services/documents-service/tests/fixtures/restraining/`. Each row is a requirement on the
reader and one check in the proof use case.

| File | What it is |
|---|---|
| `notices.json` | The source: each notice's layout, the edge it tests, what is invented, and every field's expected value as printed (null: must come back empty) |
| `TEST001.pdf` to `TEST012.pdf` | Text PDFs of the photographed notices; TEST010 is image-only and degraded, as photographed |
| `TEST001_scan.pdf`, `TEST003_scan.pdf` | Scanned copies: grey paper, skew, speckle, 120 dpi, no text layer |
| `VAR01.pdf` to `VAR07.pdf` | Invented layout variants with an amount, a date served and a response deadline |
| `expected.json` | What each file should read, generated from `notices.json`; the tests and the seed read it |

`uv run python scripts/make_restraining_fixtures.py` (in `services/documents-service`) rebuilds every file;
`tests/test_restraining_fixtures.py` fails when `expected.json` and `notices.json` disagree.

Invented, so not in any photo: TEST003's page 2 (the defendant's full SSN and a second party's number), the case
numbers cut off in the TEST001, TEST004 and TEST011 photos, and every variant. The photos stay out of ops-ai.

| Sample | Requirement | Check |
|---|---|---|
| TEST001 | The garnishee address comes from the "TO" block when another bank address appears on the page | `garnishee_address` equals the TO block |
| TEST003 (page 2 invented) | A record spanning pages stays one record: the masked SSN on page 1 and the full SSN on page 2 belong to one debtor | Both values in one record, each citing its own page |
| TEST004 or TEST005 | A masked SSN stays masked; nothing fills in digits | `ssn_last4` read, `ssn_full` null |
| TEST006 | Four address blocks compete; each address field cites its own block | Sender, debtor, attorney and recipient addresses each from their block |
| TEST007 | Absent fields are null and marked for review, never invented | Missing fields null and in `needsReview` |
| TEST008 | Two identifiers for one debtor are both kept | Federal EIN and state tax id in separate fields |
| TEST009 | One PDF with two writs is one row holding two case groups, each value kept with its own case | Two groups; Case A's EIN with Cedar Sample LLC, Case B's SSN with Reese Example |
| TEST010 | An image-only, degraded page is read through OCR, with lower confidence sent to review | Fields read; low-confidence fields in `needsReview` |
| TEST011 | An invalid-looking SSN (000-00-0000) is kept as printed and flagged | Value kept, field in `needsReview` |
| TEST012 | The document type carries provenance rules: the attorney comes from the signature block, not the letterhead | Attorney equals the signature block |
| Layout variants (invented) | VAR01 to VAR05 share one layout; VAR06 has a two-column caption and VAR07 continues onto page 2, so templates get a match, an unknown and a suggested case | Template outcome per file: matches, unknown, suggested |
| Amounts and dates (invented) | The variants carry an amount, a date served and a response deadline, which the photos lack | Amount normalised; both dates read as dates |

A `restraining_notice` document type (19 fields) is seeded with the 16 text PDFs as its samples
(`scripts/seed_document_types.py`); each field's description carries its provenance rule, such as "counsel from the
attorney signature block only". TEST009's two case groups are not samples of it: a flat type holds one debtor, and
the groups wait for tables.

## Baseline accuracy (model path)

restraining_notice v1 tested on its 16 text samples on the shared stack, 2026-10-18, alias `extract` on gpt-5-mini,
no templates, with headings in page text. 180 expected values in all.

| Measure | Value |
|---|---|
| Field accuracy as scored | 145/180, 80.6% |
| With a leading "Label \| " stripped from the value | 169/180, 93.9% |
| Model calls, cost | 16 calls, $0.0792 (the estimate said $0.0352: about 2,300 output tokens a call against the 600 it assumes) |
| Time | 7 min 23 s for the run, 27.6 s a call on average, 33.2 s the slowest |

| Edge | Result |
|---|---|
| TEST003 full SSN on page 2 | Read, last four match |
| TEST012 attorney from the signature block | Read, not the letterhead sender |
| TEST011 invalid-looking SSN | Kept as printed |
| TEST004 masked SSN stays masked | Missed: `ssn_full` filled with "\*\*\*-\*\*-4321" |
| TEST007 address not supplied | Missed: "Not supplied on this form" returned as the address |
| VAR06 two-column caption | Missed: "QUINN CAPTION, Defendant." as the name, "RESTRAINING NOTICE -against-" as the kind |
| VAR01 to VAR05, VAR07 | Every field read |

Most misses (24 of 35) are one pattern: on a table notice the model returns the table row ("Taxpayer \| Morgan
Example") instead of the value, because page text renders a table row as `label | value`.

## Accuracy, time and cost per path

Measured on the shared stack on 2026-10-19 with `experiments/measure_paths.py`: alias `extract` on gpt-5-mini at
default effort, the restraining notice v4 and the tax order type (`tax_levy`) v3 (with cleanup rules) and the two types that are not
court orders. Accuracy
counts each expected value compared as a test run compares it.

| Path | Reads | Fields right | Time a file | Cost a file |
|---|---|---|---|---|
| Model, fresh reads (5 court order, 5 other, one an OCR'd skewed scan) | 10 | 80/84 (95%) | 20.0 s mean, 10.7 to 32.5 s | $0.0044 mean, $0.0022 to $0.0062 |
| Model, stored reads (5 court order, read before the cleanup rules) | 5 | 59/65 (91%) | from the stored calls, about 25 s | from the stored calls, about $0.0055 |
| Template, suggested from one model read of each master form that is not a court order | 14 | 90/91 (99%) | 0.02 s on a text PDF or a cached scan layout; 0.42 s the first time a scan is OCR'd | none |

Page images, `experiments/measure_page_images.py`, 2026-10-19: two OCR'd court order scans read 24/25 text-only and
25/25 with the page image (the restraining notice's `notice_kind` was the miss), one image each, $0.0056 and $0.0043 a
read against $0.0044 and $0.0042 text-only. The invoice scan read by its template with a review threshold of 0.99 sent 7
crops on its re-read and read 7/7 for $0.0024. 5 calls, $0.021 in all; `pageImages` was turned off again after.

Corrections teaching the type, `experiments/measure_type_examples.py`, 2026-10-19, stopped after 5 of 10 calls
when the shared stack went down: the restraining notice scan read `notice_kind` as the synthetic-document banner, and
its correction taught that banner line as where `Notice of tax levy` is printed; another restraining notice read after
it fell from 11/11 to 9/11, `notice_kind` read as a tax order. That finding is why a correction now teaches only when
its cited line shows the corrected value; that correction would teach nothing. **Unverified:** no rerun since the fix,
so the gain from examples is not yet measured.

With scans turned upright and straightened from 1.75 degrees before OCR (layout-2), the four invoice and
statement scans, shifted and skewed, read 26/26 on the template path, about 0.9 s each for a first OCR, with no model
call (2026-10-19, read again on the shared stack); the skewed invoice's due date was the template's one miss before.

The four fresh model misses: three values on the skewed invoice scan, where OCR misread digits, and TEST009's title.
The template's one miss is that scan's due date read as 41/18/2026, which fails as a date and goes to review. The
court order fixtures are each a different layout by design, so none of them is read by a template; restraining notices
and tax orders printed from one master would be. An eleventh model call happened in the first run: a skewed statement scan
missed a template suggested before the zone cap and the model read it (6/6, 12.8 s, $0.0028), which is the intended
fallback; after the fix the template reads that scan.

## Gotchas

- files_0006 drops the moved tables and documents_0001 creates them again, so the documents chain runs after files
  (`make migrate`, `scripts/schema_sync.py`, both harnesses).
- A service token claiming a scope outside its caps in `Settings.service_scopes` is refused with 401, not 403.
