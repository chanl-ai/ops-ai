# One notice of a packet is read apart from its neighbours

Status: draft. Id: `uc-998`. Service: `documents-service`. Layers: api.

A packet arrives as one PDF holding many notices. A builder, or a workflow's Split step, finds each notice's pages;
the Extract from file step then reads one notice with `pages`, so the model sees that notice and none of its
neighbours. The packet is the generated loan packet (`services/documents-service/scripts/make_loan_packet.py`), whose
`truth.json` says which pages belong to which document. The script runs on the target stack as the builder role and
takes its model from that stack: the scripted fake answers each document with its type's `<type>_ref` field, as in
uc-997.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder splits a packet and gets each notice's pages | api | 1 | 1 |
| S2 | A builder reads one notice of the packet by its pages, and the reply names the pages it read | api | 2 | 2 |
| S3 | A builder who names a page the packet does not have is told so by a code of its own, not by an empty read | api | 3 | 3 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| A running stack with the scripted model's loan packet rules | `make up`; the rules are in `services/models-service/seed/demo-fake-openai/script.json` and are generated from the packet by `services/documents-service/scripts/loan_packet_rules.py` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 0 | Compare the scripted model's loan packet rules with the ones the packet generates | no difference |
| 1 | Upload the generated loan packet, make a team type for each kind it holds, and start a split (`POST /v1/documents/splits`) | 202; once done, the segments list the packet's documents in page order with the pages `truth.json` gives |
| 2 | Read the pages of one document that has a neighbour on each side (`POST /v1/documents/extractions` with `fileId`, the segment's `typeId` as `documentTypeId` and its `pages`) | finished; `pagesRead` is exactly the segment's pages, `readPages` is their count, and the type's `<type>_ref` value is the one the scripted model gives that document (its title line), not a neighbour's |
| 3 | Ask for that document's first page and the page after the packet's last (`pages`) | 400 `page_out_of_range`, the message naming the missing page and the packet's page count; on a packet read in the background (over 5 MB or more than 5 pages) the extraction is `failed` with the same code instead |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `documents-service/scripts/test-uc-998-api.py` | written; not run (the runner starts services with `uv`, which the builder lane does not use) |

Run: `make usecase-test UC=uc-998 LAYER=api`.

## Non-vacuous check

Step 2 fails when `pages` is not honoured: a read of the whole packet gives no `pagesRead`, and a read that sends a
neighbour's pages gives another document's `<type>_ref` value. Step 3 fails when the page is read as empty (a `done`
read with no value) or the route answers a generic `validation_failed`.

The route's behaviour is proven red to green by `services/documents-service/tests/test_extraction_pages.py` (red:
`pages: Extra inputs are not permitted`; green: four tests). This script has not been seen red or green on a stack.
