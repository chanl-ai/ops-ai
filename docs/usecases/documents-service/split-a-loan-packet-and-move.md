# A loan packet is split into its documents, each is read with its own type, and moving a page reads only the changed documents again

Status: draft. Id: `uc-997`. Service: `documents-service`. Layers: api.

A loan file arrives as one PDF holding a promissory note, a deed of trust, bank statements, pay stubs and more.
documents-service splits it into segments (a run of pages and the team's document type for them), reads each segment
with that type's fields, and keeps the split so a person can move a page from one segment to another. The packet is
the generated one (`services/documents-service/scripts/make_loan_packet.py`, one page per document), whose
`truth.json` says which pages belong to which type. The script runs on the target stack as the builder role and takes
its model from that stack: the scripted fake must answer the split with the truth's pages and types (type ids
`promissory_note`, `deed_of_trust`, `guarantee`, `closing_disclosure`, `bank_statement`, `pay_stub`, `w2_form`,
`appraisal`) and each read with its type's `<type>_ref` field.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder splits a loan packet and gets its documents back with the pages and type each one holds | api | 1, 2 | 1 |
| S2 | Each document is read with its own type's fields, not another's | api | 2 | 2 |
| S3 | A builder moves one page between two documents and only the document that gained it is read again | api | 3, 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| A running stack with the scripted model's loan packet rules | `make up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Upload the generated loan packet, make a team type for each kind it holds, and start a split (`POST /v1/documents/splits`) | 202; once done, the segments list the packet's documents in page order, each with the pages and type id `truth.json` gives |
| 2 | Read each segment's extraction (`GET /v1/documents/extractions/{id}`) | every segment with a type has one, and its document type is the segment's own |
| 3 | Move one page: the second of two neighbouring documents of one kind gives its page to the first (`PUT /v1/documents/splits/{id}/segments` with the revision from step 1) | 200 |
| 4 | Wait for the reads and compare extraction ids with step 2 | the first document holds both pages and the second is gone; the first has a new extraction and every other document keeps the one it had |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `documents-service/scripts/test-uc-997-api.py` | written, not yet run |

## Non-vacuous check

Step 4: a move that re-reads every document changes every extraction id, and one that re-reads none leaves the gained
page unread; the check passes only when exactly one id changed. Not yet run on a stack: the runner refuses a stack
started from another tree, and this tree has none. The routes it calls answer 404 today (the API tests in
`services/documents-service/tests/test_splits.py` fail on that), so step 1 is expected to fail first.
