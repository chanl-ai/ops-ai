# A source whose document failed to read says Degraded with the count

Status: draft. Id: `uc-1008`. Service: `kb-service`. Layers: api.

Short title: A source whose document failed to read says Degraded with the count

## Story

As a builder at a payroll team, I want a knowledge base's source to say when one of its documents could not be read,
with how many, so that I fix the file before staff ask about it, and so that the index job that took it in shows the
failure instead of a clean run.

## People

| Person | Role | Does what |
|---|---|---|
| The builder account | builder | Makes the base, adds the files, reads the overview and the source's runs, replaces the failed file |

## In this example

In this example we will add a member FAQ and a password-protected PDF to a new knowledge base. The PDF is read after
the sync has ended and fails, so its outcome reaches the sync's run late. It assumes a local stack or the staging
install with real reading. Everything the run makes carries the run's own prefix and is deleted at the end, also when a
step fails.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds a readable file and a locked one, and the locked one is listed as failed | api | 1 | 1 |
| S2 | The source on the overview reads Degraded with 1 failed document, as the base does, and its state stays healthy | api | 2-3 | 2 |
| S3 | The sync's run and the base's index job count the late failure: Failed 1, Reading 0 | api | 4-5 | 4 |
| S4 | A readable copy under the same name returns the source and the base to Healthy | api | 6 | 6 |

## Preconditions

| Needs | How |
|---|---|
| A stack with documents-service reading files | `make up`, or staging with `~/.config/ops-ai/staging-roles.env` |
| A host | A local stack, or `OPS_USECASE_BASE_URL` and `OPS_USECASE_STAGING_HOST` for staging; any other deployed host is refused |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Add the FAQ text file and a password-protected PDF to a new base | The FAQ is indexed; the PDF failed |
| 2 | Open the base overview | The source's health says degraded, its failed count is 1, and the base says degraded |
| 3 | Read the source's health state | Healthy, with no failing-since date: the sync ran, a document failed |
| 4 | Open the source's newest run | Counts read Failed 1 and Reading 0 |
| 5 | Read the base's index jobs | One job shows Failed 1 |
| 6 | Add a readable PDF under the same name, then open the overview | The source is not degraded and the base is healthy |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1008-api.py` | written, not yet run |

The console's overview row (Degraded and the count, no link) has no ui script: the runner takes no new console tests
for now. The changed screens are walked at 1440 and 390 as an admin and a viewer instead.

## Non-vacuous check

Step 4 fails on develop before this change: the late failure left the run at Reading 1, Failed 0. Step 2 fails while
the source's health has no `degraded`. Both are the checks the red kb-service tests pinned first
(`services/kb-service/tests/test_failed_document_shown_everywhere.py`).
