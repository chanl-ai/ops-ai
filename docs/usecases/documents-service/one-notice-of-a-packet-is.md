# One notice of a packet is read apart from its neighbours

Status: draft. Id: `uc-998`. Service: `documents-service`. Layers: api, sdk, ui.

A packet arrives as one PDF holding many notices. A workflow's Split step finds each notice's pages and a Start
workflow step starts one run per notice; each run's Extract from file step reads its notice with `pages`, so the model
sees that notice and none of its neighbours. The packet is the generated loan packet
(`services/documents-service/scripts/make_loan_packet.py`) with one routing sheet added on its end (`cover=True`),
which names no loan document, so the split answers it `unknown` and gives it no type. The generator's truth says which
pages belong to which document. The scripts run on the target stack as the builder role and take their model from that
stack: the scripted fake answers each document with its type's `<type>_ref` field, as in uc-997, and answers this
longer packet's split with the routing sheet as a segment of its own. uc-997 and `read_answers()` keep the packet
without the sheet. The demo's notice workflow holds the sheet for a person; it does not read it with Detect over its own
pages. That read is proved by the engine's `test_a_child_reads_only_the_pages_it_was_given` (its `detect` case), so a
workflow built on the notice's `type` being empty can choose either.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder splits a packet and gets each notice's pages | api | 1 | 1 |
| S2 | A builder reads one notice of the packet by its pages, and the reply names the pages it read | api | 2 | 2 |
| S3 | A builder who names a page the packet does not have is told so by a code of its own, not by an empty read | api | 3 | 3 |
| S4 | A builder publishes a workflow that splits a packet and starts a run for each notice | api | 4 | 4 |
| S5 | The workflow's Split step finds the packet's notices, and the run ends having started them | api | 5 | 5 |
| S6 | Each notice gets its own run, given the split, its document, type, confidence and pages; a notice the split has no type for gets one too, flagged by its empty type and its confidence, not skipped | api | 5-6 | 6 |
| S7 | Each typed notice's run reads its own pages and gets its own type's field, not a neighbour's; the untyped one is held for a person, not read | api | 5-7 | 7 |
| S8 | A builder sets the page range of the notice workflow's Extract step in the editor, publishes both workflows, runs the packet from the editor, and reads on the run page one started run for each notice and the routing sheet held for a person | ui | 8 | 8 |
| S9 | A developer publishes the two workflows through the Python SDK | sdk | 4 | 4 |
| S10 | Through the SDK, the packet workflow's run ends having started a run for each notice | sdk | 5 | 5 |
| S11 | Through the SDK, each notice's run is given the split, its document, type, confidence and pages, the untyped one included | sdk | 5-6 | 6 |
| S12 | Through the SDK, each typed notice's run reads its own pages and the untyped one is held for a person | sdk | 5-7 | 7 |
| S13 | A member of the team opens the packet's run and the held notice's run and sees the rows the builder saw, at both widths | ui | 9 | 9 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| A running stack with its workflow worker and the scripted model's loan packet rules | `make up`; the rules are in `services/models-service/seed/demo-fake-openai/script.json` and are generated from the packet by `services/documents-service/scripts/loan_packet_rules.py` |
| AI steps on for the team | The scripts turn them on for the acting team as a builder may, and put the team's setting back when they end |
| The packet's team types (every layer) | Each layer makes one for each kind of loan document as the builder (`POST /v1/document-types`; id and name the kind, one text field `<kind>_ref`), created or already there. The ui stack seeds the demo's types into Operations before the script starts, `bank_statement` among them with `account_holder` required. The scripted model reads a type by its `<kind>_ref` field, so on the local ui stack the script gives a type already there a version holding only that field. On a deployed host a type already there is left as it is |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 0 | Compare the scripted model's loan packet rules with the ones the packet generates | no difference |
| 1 | Upload the generated loan packet with its routing sheet, make a team type for each kind of loan document it holds (none for the sheet), and start a split (`POST /v1/documents/splits`) | 202; once done, the segments list the packet's documents in page order with the pages the generator's truth gives, the routing sheet last with no type |
| 2 | Read the pages of one document that has a neighbour on each side (`POST /v1/documents/extractions` with `fileId`, the segment's `typeId` as `documentTypeId` and its `pages`) | finished; `pagesRead` is exactly the segment's pages, `readPages` is their count, and the type's `<type>_ref` value is the one the scripted model gives that document (its title line), not a neighbour's |
| 3 | Ask for that document's first page and the page after the packet's last (`pages`) | 400 `page_out_of_range`, the message naming the missing page and the packet's page count; on a packet read in the background (over 5 MB or more than 5 pages) the extraction is `failed` with the same code instead |
| 4 | Save and publish two workflows: one that reads a notice (an If step on `$.input.type`; with a type, Extract from file over `$.input.pages` and that document type; without one, an end that holds the notice for a person), and one that splits a packet (a Split a file step, then a Start workflow step for each of `$.nodes.split.out.documents`, whether the split ended `ok` or `review`) | both saved (201) and published, approved |
| 5 | Run the packet workflow on the uploaded packet and wait for it and for every run it started | the run succeeds and ends `started`; the Split step's output lists the notices the generator's truth gives plus the routing sheet, with the pages and type of each, the sheet's type empty |
| 6 | List the runs of the notice workflow | one run per document the split listed, the routing sheet among them; each run's input holds `splitId`, `fileId`, `documentId`, `confidence` and `pages` as that document had them, and `type` as the split gave it, which is empty (null or `unknown`) for the sheet; no team type was made for it |
| 7 | Read each notice run's Extract step | each typed notice's run succeeded; `pagesRead` is the notice's pages, and the type's `<type>_ref` value is the one the scripted model gives that notice; the routing sheet's run ended held for a person and ran no Extract step |
| 8 | In the console as a builder (ui layer only): save the two workflows from step 4 as drafts with every setting but the notice workflow's Page numbers; open the notice workflow, set the Extract step's Page numbers to the run's `pages` and publish; open the packet workflow, see its Split step's File set from the run's file, and publish; start it from the editor on the uploaded packet as a live run; open the run | the run page lists "Runs it started" with one row for each notice, the routing sheet's row ending "Held for a person" and each typed notice's row "Read" or "Needs a look"; each started run's input and Extract step read as in steps 6 and 7; the page does not scroll sideways at 1440 or 390 |
| 9 | In the console as a member (ui layer only): the team's viewer signs in, opens the packet's run page, then the run of the notice held for a person, at 1440 and 390 | the packet run lists the same rows, in the same states, as the builder saw in step 8; the held notice's run lists its hold step and no Extract step; neither page scrolls sideways |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `documents-service/scripts/test-uc-998-api.py` | written; not run (the runner starts services with `uv`, which the builder lane does not use) |
| sdk | `documents-service/scripts/test-uc-998-sdk.py` | written; not run, as above; steps 4 to 7 through the Python SDK (`ops.workflows`) |
| ui | `documents-service/scripts/test-uc-998-ui.mjs` | written; not run (needs a stack with the console, the worker and the scripted model); step 8 as the builder and step 9 as a member, at 1440 and 390 |

Run: `make usecase-test UC=uc-998 LAYER=api`, the same with `LAYER=sdk` and `LAYER=ui`. On the walk box:
`make box-usecases NAME=ops-ai-box-1 UC=uc-998 LAYER=api` and the same with `LAYER=sdk` and `LAYER=ui`.
The api and sdk scripts share the workflows and the checks in `documents-service/scripts/packet_workflows.py`; the ui
script takes the packet, the workflows and the scripted answers from the same module. The runner reads a ui script from
`scripts/` beside the others; the job-folder `ui.mjs` is not resolved yet, so this use case stays in the service folder
until it is.

## Non-vacuous check

Step 2 fails when `pages` is not honoured: a read of the whole packet gives no `pagesRead`, and a read that sends a
neighbour's pages gives another document's `<type>_ref` value. Step 3 fails when the page is read as empty (a `done`
read with no value) or the route answers a generic `validation_failed`.

Step 4 fails when the team has no Split step (the workflow is refused as an unknown step) or AI steps are off. Step 5
fails when the Split step does not run or ends by its error port. Step 6 fails when a document is skipped (fewer runs
than documents, the routing sheet being the one most likely left out) or a run is started without what the split knew
of its notice. Step 7 fails when a run reads a neighbour's pages or the whole packet, or reads the sheet.

Step 8 fails when the Page numbers set in the editor is not stored (the stored version has no `pages`, so each run
reads the whole packet and its `pagesRead` is not its notice's pages), when the Split step does not read the run's file,
when the run page lists fewer rows than notices, or when the routing sheet's row is read, not held for a person. The
workflows are saved with their other settings through the API first because a version with a failing check is refused;
the editor is where the page range is set, and the packet workflow's wiring is not dragged. Step 8 also fails when the
packet's `bank_statement` type is left with the fields the ui stack seeds: the scripted model finds no
`bank_statement_ref` to answer, so each statement ends "Not read" with no `pagesRead`.

Step 9 fails when a member of the team cannot open the run page or sees other rows or states than the builder did, when
the held notice's run shows an Extract step, or when either page scrolls sideways.

The route's behaviour is proven red to green by `services/documents-service/tests/test_extraction_pages.py` (red:
`pages: Extra inputs are not permitted`; green: four tests). These scripts have not been seen red or green on a stack.
