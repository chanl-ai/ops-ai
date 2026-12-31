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
| S4 | A person who opens the file finds its split, and sees which values its documents do not agree on | api | 5, 6 | 6 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| A running stack with the scripted model's loan packet rules | `make up`; the rules are in `services/models-service/seed/demo-fake-openai/script.json` and are generated from the packet by `services/documents-service/scripts/loan_packet_rules.py` (committed; `--write` puts them in by hand, `--check` compares) |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 0 | Compare the scripted model's loan packet rules with the ones the packet generates | no difference: a packet changed without its rules would be split and read wrongly |
| 1 | Upload the generated loan packet with a comment of this run's after its last byte, make a team type for each kind it holds (a type of that id with no field but `<type>_ref` is an earlier run's leftover and is deleted first), and start a split (`POST /v1/documents/splits`) | 202; once done, the segments list the packet's documents in page order, each with the pages and type id `truth.json` gives |
| 2 | Read each segment's extraction (`GET /v1/documents/extractions/{id}`) | every segment with a type has one, finished, with the segment's own document type and the `<type>_ref` value the scripted model gives that document (its title line) |
| 3 | Move one page: the second of two neighbouring documents of one kind gives its page to the first (`PUT /v1/documents/splits/{id}/segments` with the revision from step 1) | 200 |
| 4 | Wait for the reads and compare extraction ids with step 2 | the first document holds both pages and the second is gone; the first has a new extraction holding the same value as before and every other document keeps the one it had |
| 5 | Ask for the file's splits (`GET /v1/documents/splits?fileId=`) | one split, `current`, with the layout step 3 saved |
| 6 | Ask where its documents differ (`GET /v1/documents/splits/{id}/differences`), correct the last pay stub's value, and ask again | nothing at first, since documents of one kind print one title; then the pay stubs' field alone, with the value each one holds |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `documents-service/scripts/test-uc-997-api.py` | passes on the use cases box, 10 of 10 checks, twice in a row, the first with a killed run's leftovers in place (2026-12-11) |

## Non-vacuous check

Step 4: a move that re-reads every document changes every extraction id, and one that re-reads none leaves the gained
page unread; the check passes only when exactly one id changed.

Red, with the split routes and without the scripted model's loan packet rules (walk box, stack serving `2741df0a3`):
the model had no answer for the split, so it ended `failed` and the packet never got its documents.

    FAIL 1 the packet is split into the documents it holds, with the pages and type of each: {'status': 202, ... 'got': [], 'want': [('promissory_note', [1, 2]), ('deed_of_trust', [3, 4, 5]), ...]}
    FAIL 2 each document is read with its own type's fields: {'read': 0, 'wrong': []}
    FAIL 3 moving a page into the neighbouring document is accepted: {"success":false,"error":{"code":"conflict","message":"The split is failed; pages move once it is done.","status":409, ...
    FAIL        uc-997 api  3 check(s) failed; 4 passed, 3 failed

Red, with the split rule and a read rule that did not match the page text (walk box, stack serving `51e16b841`): the
split was answered, every read ended `failed` with `schema_error`, and steps 2 and 4 went red on the read's status and
value, not on the segment layout, which was right.

    FAIL 2 each document is read with its own type's fields: {'read': 14, 'wrong': [('promissory_note', 1, (None, {'status': 'failed', 'error': {'code': 'schema_error', ...
    FAIL 4 only the document that gained the page is read again, and every other keeps its reading: {'layout': [...], 'changed': [11], 'again': (None, {'status': 'failed', ...
    FAIL        uc-997 api  2 check(s) failed; 7 passed, 2 failed

Green, with the rules in `script.json` (walk box, stack serving `2d6323fe7`): all 14 reads are `done` with the
generated answer, and exactly the document that gained the page has a new extraction.

    PASS        uc-997 api  9 checks passed

Red, with the eight team types a killed run left behind (use cases box, stack serving `bc008e24e`; the run was killed
once the file and the eight types were made, so it deleted none of them, and the script before this fix read a type's
`fields` at the top where they sit under `versions`, so it could not tell a leftover from a type the team made): each
type is refused with 409 `name_taken` and step 0 fails once per type.

    FAIL 0 the team type promissory_note is made: {"success":false,"error":{"code":"name_taken","message":"A document type named promissory_note or with id promissory_note exists.","status":409, ...
    FAIL 0 the team type appraisal is made: {"success":false,"error":{"code":"name_taken","message":"A document type named appraisal or with id appraisal exists.","status":409, ...
    FAIL        uc-997 api  8 check(s) failed; 8 passed, 8 failed

Green, with the same eight leftover types and the killed run's file still on the box, then again straight after (use
cases box, stack serving `dd44fc8ba`): the run deletes each leftover type, makes it again, and deletes its own on the
way out, so the second run finds none of the first run's types and passes the same checks. The killed run's file stays
on the box: each run's packet carries its own comment, so Files never hands a run that file or the split in it.

    PASS        uc-997 api  10 checks passed

The rules are generated by `services/documents-service/scripts/loan_packet_rules.py` from `make_loan_packet.py`, one
for the split and one per document, each keyed on the packet's fax header, which no other prompt in the demo carries.
They are committed in `script.json`; the run only compares them (step 0 fails when `script.json` and the generator
differ) and writes no repo file.
