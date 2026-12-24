# Keep a document's trust current

Status: draft. Id: `uc-kb-2`. Service: `kb-service`. Layers: api, cli, ui.

Short title: Verify, flag and outdate a document

## Story

As a builder, I want to verify documents until a date and mark old ones outdated, so that agents cite what is current.

## Who may flag

Anyone who can read a base may flag a document in it, once while their flag is open (decided 2026-12-24). A Viewer
can; a Chat user cannot read a base, so cannot flag.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Admin verifies Wire fees with a review date | The sheet shows Verified and the date |
| 2 | Admin asks an agent about the wire fee | The answer cites Wire fees as verified |
| 3 | Viewer flags Wire fees as outdated, with a note | The sheet shows Check requested; the agent still cites it |
| 4 | Admin opens Needs my check | Wire fees is listed with the flag and its note |
| 5 | Admin marks Wire fees outdated and asks the agent again | The agent does not cite it and answers with the base's message |
| 6 | Admin clears the mark, sets the review date to yesterday and opens the document | Verification expired, stale: review overdue |
| 7 | A Chat user tries to flag, verify and mark Wire fees outdated | Each is refused with 403: a Chat user cannot read a base |
| 8 | Steps 1, 3 and 6 as Admin and Viewer at 1440 and 390 wide | Each state is in words and nothing is clipped |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-kb-2-api.py` | passes on a local stack |
| cli | `kb-service/scripts/test-uc-kb-2-cli.py` | steps 1, 2, 3 and 6; passes on a local stack |
| ui | `kb-service/scripts/test-uc-kb-2-ui.mjs` | steps 1, 3 to 6 and 8; passes on a local stack |
