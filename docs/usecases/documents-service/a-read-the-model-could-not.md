# A read the model could not finish goes to a person who must fill the required fields

Status: draft. Id: `uc-999`. Service: `documents-service`. Layers: api, sdk.

Short title: An unfinished read waits for a person to type its required fields

## Story

As a reviewer, I want a file the model could not read to reach me with every required field marked, and to be unable
to confirm or approve it until I have typed them, so that an empty read never moves a case on.

## People

| Person | Role | Does what |
|---|---|---|
| Maya Okafor | member of the court orders team | Opens the task, types the required fields from the page, approves |
| Dana Reyes | team admin | Chooses what an unfinished read becomes: a task for a person, or a failed read |

## In this example

In this example a court order is read with the team's restraining notice type, whose debtor and case number are
required. The scripted model's replies end early on every ask. It assumes the team keeps the defaults: one more ask
(`extractRetries` 1) and then a person (`extractAfterRetry` review).

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A read whose replies keep ending early is asked twice, then waits for a person with its required fields named | api | 1, 2 | 2 |
| S2 | The person cannot confirm until every required field has text, and then can | api | 3, 4 | 3 |
| S3 | A team that chose to fail an unfinished read gets a failed read that says how the reply ended | api | 5 | 5 |
| S4 | A task for an unfinished read refuses Approve until the required fields are typed, and the next step gets what was typed | api | 6, 7 | 6 |
| S5 | A developer sees the refusal and the fields it names through the Python SDK | sdk | 3 | 3 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The scripted model | models-service on the fake OpenAI with a rule for the notice whose reply ends early: `"ends": "cut_off"` (or `empty`, `declined`, `filtered`), optionally `"ends_times": 1` so the second ask answers as written (`services/models-service/scripts/fake_openai/app.py`, rules in `docs/services/models-service/overview.md`) |
| A workflow with a document read step then a Human Task that is editable | the court orders template |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Read `TEST001.pdf` with the restraining notice type (`POST /v1/documents/extractions`) and wait for it | Done with outcome `review`; every value null; `needsReview` is the required keys; `reason.code` `incomplete_reply`, `reason.tries` 2 |
| 2 | Read the events documents-service sent for it | `extraction.finished` was sent and `extraction.read` was not, so Save data on file saved nothing |
| 3 | Confirm the read at its revision (`POST /v1/documents/extractions/{id}/confirm`) | 409 `required_fields_empty`, `details.fields` naming debtor and case number; the SDK raises the same with the fields |
| 4 | Correct both fields, then confirm again | 200, the read is confirmed with the typed values |
| 5 | Set `extractAfterRetry` to `fail` for the team and read the file again | Status `failed`, code `reply_cut_off`, the first ask's code; no task opens |
| 6 | Run the court orders workflow on the file and approve its task with no values (`POST /reviews/{id}/decision` on agents-service) | 400 `required_fields_empty` with `details.fields`; the task stays open |
| 7 | Approve again with `edited` holding both required fields | 200; the next step receives the typed values |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `documents-service/scripts/test-uc-999-api.py` | not written: the fake now ends a reply early; the script and a stack run are still to do |
| sdk | `documents-service/scripts/test-uc-999-sdk.py` | not written: same |

The console is walked by hand for this change: the notice reading why nothing was read, "Not read" in each value, the
Required badge, and Approve disabled with "Fill 2 required fields first: Debtor, Case number." until both are typed.

## Non-vacuous check

The service suites carry the same failures through the real routes: `services/documents-service/tests/test_incomplete_replies.py`
and `tests/test_required_fields_filled.py`, `services/agents-service/tests/engine/test_required_fields_empty.py` and
`tests/unit/test_review_document_read.py`. Each was red at the writer's commit and green after the build; the stack
run of this page has not happened.
