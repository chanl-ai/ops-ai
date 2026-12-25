# Add Word forms and macro-enabled Office files

Status: current. Id: `uc-1011`. Service: `kb-service`. Layers: sdk.

Short title: Add Word forms and macro-enabled Office files

## Story

As a risk analyst, I want to add the Office files my team already has to a knowledge base, whatever shape they are
saved in, so that an agent can answer from them without anyone saving them again as plain .docx first.

## People

| Person | Role | Does what |
|---|---|---|
| Ngozi Okafor | member | Owns the Treasury risk knowledge base and uploads the team's files |

## In this example

In this example we will upload five files to a knowledge base: a Word risk form whose answers sit in form fields and a
text box, a macro-enabled memo (.docm), a macro-enabled rates workbook (.xlsm), a macro-enabled deck (.pptm) and the
same risk form saved in the old Word format (.doc). It assumes the team's documents service can reach the document
converter, which reads an old .doc from its drawn pages.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | Ngozi uploads a Word form and its form-field answers are read | sdk | 1 | 1 |
| S2 | Ngozi uploads macro-enabled Word, Excel and PowerPoint files and each is read | sdk | 2-4 | 3 |
| S3 | Ngozi uploads an old .doc file and it is read instead of refused | sdk | 5 | 5 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The document converter | `make box-usecases ... CONVERTER=1` on the box, or `make converter-up` locally |
| The sample files | `packages/ops_ingest/tests/fixtures/`, rebuilt with `build_fixtures.py` (the .doc is the form saved as .doc) |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Upload `risk_form.docx` and add it to the base | Indexed; its text holds the owner, the approver and the text-box rating |
| 2 | Upload `escrow_memo.docm` | Indexed; its text holds the second-approver rule |
| 3 | Upload `rates.xlsm` | Indexed; its text holds the savings rate |
| 4 | Upload `pilot_deck.pptm` | Indexed; its text holds the slide title |
| 5 | Upload `risk_form_legacy.doc` | Indexed; its text holds the risk owner |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| sdk | `kb-service/scripts/test-uc-1011-sdk.py` | written |

## Gaps

| Gap | Card |
|---|---|
| The CLI has no upload command for a knowledge base's files | card: bugs-knowledge |

## Non-vacuous check

Step 5 fails with "older format that cannot be read" while documents-service does not draw `application/msword`, and
step 3 fails with "is a type of file that cannot be read" while the macro-enabled workbook type has no reader.
