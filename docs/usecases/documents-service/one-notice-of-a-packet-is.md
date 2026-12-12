# One notice of a packet is read apart from its neighbours

Status: draft. Id: `uc-998`. Service: `documents-service`. Layers: api, sdk.

A packet arrives as one PDF holding many notices. A workflow's Split step finds each notice's pages and a Start
workflow step starts one run per notice; each run's Extract from file step reads its notice with `pages`, so the model
sees that notice and none of its neighbours. The packet is the generated loan packet
(`services/documents-service/scripts/make_loan_packet.py`), whose `truth.json` says which pages belong to which
document. The scripts run on the target stack as the builder role and take their model from that stack: the scripted
fake answers each document with its type's `<type>_ref` field, as in uc-997.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder splits a packet and gets each notice's pages | api | 1 | 1 |
| S2 | A builder reads one notice of the packet by its pages, and the reply names the pages it read | api | 2 | 2 |
| S3 | A builder who names a page the packet does not have is told so by a code of its own, not by an empty read | api | 3 | 3 |
| S4 | A builder publishes a workflow that splits a packet and starts a run for each notice | api, sdk | 4 | 4 |
| S5 | The workflow's Split step finds the packet's notices, and the run ends having started them | api, sdk | 5 | 5 |
| S6 | Each notice gets its own run, given the split, its document, type, confidence and pages, a notice the split is unsure of included | api, sdk | 5 | 6 |
| S7 | Each notice's run reads its own pages and gets its own type's field, not a neighbour's | api, sdk | 5 | 7 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| A running stack with its workflow worker and the scripted model's loan packet rules | `make up`; the rules are in `services/models-service/seed/demo-fake-openai/script.json` and are generated from the packet by `services/documents-service/scripts/loan_packet_rules.py` |
| AI steps on for the team | The scripts turn them on for the acting team as a builder may, and put the team's setting back when they end |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 0 | Compare the scripted model's loan packet rules with the ones the packet generates | no difference |
| 1 | Upload the generated loan packet, make a team type for each kind it holds, and start a split (`POST /v1/documents/splits`) | 202; once done, the segments list the packet's documents in page order with the pages `truth.json` gives |
| 2 | Read the pages of one document that has a neighbour on each side (`POST /v1/documents/extractions` with `fileId`, the segment's `typeId` as `documentTypeId` and its `pages`) | finished; `pagesRead` is exactly the segment's pages, `readPages` is their count, and the type's `<type>_ref` value is the one the scripted model gives that document (its title line), not a neighbour's |
| 3 | Ask for that document's first page and the page after the packet's last (`pages`) | 400 `page_out_of_range`, the message naming the missing page and the packet's page count; on a packet read in the background (over 5 MB or more than 5 pages) the extraction is `failed` with the same code instead |
| 4 | Save and publish two workflows: one that reads a notice (Extract from file over `$.input.pages`, with the document type from `$.input.type`), and one that splits a packet (a Split a file step, then a Start workflow step for each of `$.nodes.split.out.documents`) | both saved (201) and published, approved |
| 5 | Run the packet workflow on the uploaded packet and wait for it and for every run it started | the run succeeds and ends `started`; the Split step's output lists the notices `truth.json` gives, with the pages and type of each |
| 6 | List the runs of the notice workflow | one run per document the split listed, the notice the split is unsure of (untyped or low confidence) among them; each run's input holds `splitId`, `fileId`, `documentId`, `type`, `confidence` and `pages` as that document had them |
| 7 | Read each notice run's Extract step | the run succeeded; `pagesRead` is the notice's pages, and the type's `<type>_ref` value is the one the scripted model gives that notice |

The scripted model's packet holds no notice the split is unsure of (every segment is typed and found on its page), so
step 6 proves the unsure notice is started through the engine's own test
(`packages/ops_engine/tests/test_split_step.py`, the notice the split is unsure of), and the script prints a note when
the packet has none.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `documents-service/scripts/test-uc-998-api.py` | written; not run (the runner starts services with `uv`, which the builder lane does not use) |
| sdk | `documents-service/scripts/test-uc-998-sdk.py` | written; not run, as above; steps 4 to 7 through the Python SDK (`ops.workflows`) |

Run: `make usecase-test UC=uc-998 LAYER=api` and `make usecase-test UC=uc-998 LAYER=sdk`. On the walk box:
`make box-usecases NAME=ops-ai-box-1 UC=uc-998 LAYER=api` and the same with `LAYER=sdk`.
Both scripts share the workflows and the checks in `documents-service/scripts/packet_workflows.py`.

## Non-vacuous check

Step 2 fails when `pages` is not honoured: a read of the whole packet gives no `pagesRead`, and a read that sends a
neighbour's pages gives another document's `<type>_ref` value. Step 3 fails when the page is read as empty (a `done`
read with no value) or the route answers a generic `validation_failed`.

Step 4 fails when the team has no Split step (the workflow is refused as an unknown step) or AI steps are off. Step 5
fails when the Split step does not run or ends by its error port. Step 6 fails when a document is skipped (fewer runs
than documents) or a run is started without what the split knew of its notice. Step 7 fails when a run reads a
neighbour's pages or the whole packet.

The route's behaviour is proven red to green by `services/documents-service/tests/test_extraction_pages.py` (red:
`pages: Extra inputs are not permitted`; green: four tests). These scripts have not been seen red or green on a stack.
