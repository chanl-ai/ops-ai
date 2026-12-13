# A read the model could not finish goes to a person who must fill the required fields

Status: draft. Id: `uc-999`. Service: `documents-service`. Layers: api, sdk, ui.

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
| S1 | A read whose replies keep ending early is asked twice, then waits for a person with its required fields named | api | 1 | 1 |
| S2 | The person cannot confirm until every required field has text, and then can | api | 2, 3 | 2 |
| S3 | A team that chose to fail an unfinished read gets a failed read that says how the reply ended | api | 4 | 4 |
| S4 | A task for an unfinished read refuses Approve until the required fields are typed, and the next step gets what was typed | api | 5, 6 | 5 |
| S5 | A developer sees the refusal and the fields it names through the Python SDK | sdk | 2 | 2 |
| S6 | A reviewer opens the task in Human Tasks, sees why nothing was read and which fields are required, cannot approve until both are typed, and the next step gets what she typed | ui | 7, 8, 9 | 2, 3, 4, 5 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The scripted model | models-service on the fake OpenAI with a rule for the notice whose reply ends early: `"ends": "cut_off"` (or `empty`, `declined`, `filtered`), optionally `"ends_times": 1` so the second ask answers as written (`services/models-service/scripts/fake_openai/app.py`, rules in `docs/services/models-service/overview.md`); `docs/usecases/lib/unfinished_read.py` writes it for this use case |
| A workflow with a document read step then a Human Task that is editable | the script publishes its own: Extract from file with the restraining notice type, then Check the read |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Read `TEST001.pdf` with the restraining notice type (`POST /v1/documents/extractions`) and wait for it | Done with outcome `review`; every required value null; `needsReview` is the required keys; `reason.code` `incomplete_reply`, `reason.tries` 2 |
| 2 | Confirm the read at its revision (`POST /v1/documents/extractions/{id}/confirm`) | 409 `required_fields_empty`, `details.fields` naming case number and debtor; the SDK raises `Conflict` with the same fields and the read keeps its revision |
| 3 | Type both fields, then confirm again | 200, the read is confirmed with the typed values |
| 4 | Set `extractAfterRetry` to `fail` for the team and read the file again | Status `failed`, code `reply_cut_off`, the first ask's code; no task opens |
| 5 | Run the court orders workflow on the file and approve its task with no values (`POST /reviews/{id}/decision` on agents-service) | 400 `required_fields_empty` with `details.fields`; the task stays open |
| 6 | Approve again with `inputs.edited` holding both required fields | 200; the next step receives the typed values |
| 7 | In the console, Maya opens the run's task in Human Tasks (`/reviews?review=<run>:check:1`) | The notice reads "The model did not finish reading this file, even after trying again. Type the required fields yourself."; Case number and Debtor carry Required and their boxes are empty |
| 8 | She chooses Approve, then types the case number only | Decide is disabled and says "Fill 2 required fields first" naming Case number and Debtor; with the case number typed it says "Fill 1 required field first: Debtor." and stays disabled |
| 9 | She types the debtor and presses Decide | Decide is enabled and the decision is sent with both typed values and answers 200; the run ends `typed` and its output holds the case number and the debtor |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `documents-service/scripts/test-uc-999-api.py` | steps 1 to 5 pass; step 6 is red (see Known red) |
| sdk | `documents-service/scripts/test-uc-999-sdk.py` | passing, `make usecase-test UC=uc-999 LAYER=sdk` |
| ui | `documents-service/scripts/test-uc-999-ui.mjs` | written, not yet run: it has never been seen red or green and needs a box run (`make usecase-test UC=uc-999 LAYER=ui`); its checks 4 and 5 are the console path of Known red and wait on the same run as api step 6 |

The events documents-service sends for an unfinished read (`extraction.finished` sent, `extraction.read` not, so Save
data on file saves nothing) have no public route that lists them, so no layer here proves them; the service suite
`services/documents-service/tests/test_incomplete_replies.py` does.

The ui script drives the console as Maya, the reviewer: the notice reading why nothing was read, the Required badge on
the case number and the debtor, Approve held back until both are typed, and the decision going through. The "Not read"
placeholder in a value shows only on a decided task, so the script does not look for it on the open one.

## Known red

| Step | Since | Why | Fix |
|---|---|---|---|
| 6 (api), 9 (ui) | the unfinished read hand-off | A workflow whose Check the read step is editable on `$.nodes.read.out.fields`, the shape of the seeded levy_read_one, never accepted the typed values of a one-record read. The console's list of records was refused with 400 "A correction has the same fields as what was read."; a dict of the fields was accepted and then Approve still named case_no and debtor_name, because only a list of records counted as a correction (`engine_reviews.py:_refuse_empty_required` read `corrected` only for a list). `$.nodes.read.out.records` is empty for a one-record type, so a step cannot be made editable on it either | The fix is in the tree (`engine_reviews.py:correction` puts the console's one-record list back on the fields and `_corrected` reads it), proved by the service tests only; this row stays until a box run of `test-uc-999-api.py` passes step 6 and `test-uc-999-ui.mjs` passes checks 4 and 5. Card: bugs-workflows |

## Non-vacuous check

The same scripts with the model's reply left whole (the rule's `"ends": "cut_off"` removed), run on a stack of this
tree's code on 2026-12-13, failed:

- sdk: `FAIL 2 the SDK raises Conflict naming case_no and debtor_name for a read the model never finished, and confirms
  nothing: {'refused': 'None', 'details': None, 'revision': 2}`
- api: `FAIL 1 a notice whose replies keep ending early is asked twice ... {'read': {'status': 'done', 'outcome':
  'review', 'needsReview': ['notice_kind'], 'reason': None}, ...}`, `FAIL 2 confirming the read is refused with 409 ...
  {'got': (200, None, None), ...}`, `FAIL 4 a team that chose to fail an unfinished read ... 'read': {'status': 'done',
  'outcome': 'review', 'error': None, 'reason': None}` and `FAIL 5 approving the task with nothing typed is refused
  with 400 ... 'approve': (200, None, None), 'task': 'approved'`.

The service suites carry the same failures through the real routes: `services/documents-service/tests/test_incomplete_replies.py`
and `tests/test_required_fields_filled.py`, `services/agents-service/tests/engine/test_required_fields_empty.py` and
`tests/unit/test_review_document_read.py`. Most of those drive a list of records; the one-record read, which is the
case step 6 found, is driven by `test_required_fields_empty.py` (refused until typed, then the next step receives the
typed fields), `tests/unit/test_engine_review_view.py` (the console's list is put back on the fields) and
`test_review_document_read.py` (the decided review shows the corrected values).
