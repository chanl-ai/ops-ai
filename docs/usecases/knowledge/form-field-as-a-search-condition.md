# A filled PDF form is found by a condition on one of its fields

Status: draft for review.

In this example we will add a motor insurer's filled claim form to a file source that maps the form field `PolicyNumber` to the document detail `policy`, and search with a condition on that detail. It assumes a fillable PDF whose text field `PolicyNumber` holds MC-55820713.

| Use case | |
|---|---|
| Id | `uc-1262` |
| Area | Knowledge |
| Runs | The HTTP API, from its own script |
| Run it | `make usecase-test UC=uc-1262 LAYER=api` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The builder account | Builder | the `builder` role's seeded person |

## Before you start

| Needs | How |
|---|---|
| A running local stack with the knowledge, files, documents and platform services | `make up`, then `make health` |
| The seeded builder | The dev seed; the script signs in as the builder role |
| The file | Made in memory by the script's builders, so no real file is committed |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder adds a filled form to a source that maps a form field to a document detail, and the typed value is searchable | api | 1 | 1 |
| S2 | A search with the condition "policy is MC-55820713" finds the form, and with another policy's number finds nothing | api | 2-3 | 3 |

## Steps

### 1. Add the form to a source with a mapping

Make a file source with `metadataMapping` of `policy` from `field:PolicyNumber` and a base on it, add `motor-claim.pdf` and sync; then search for "PolicyNumber MC-55820713" with no condition.

Expected: the form is indexed and a passage holds MC-55820713.

### 2. Search with the form's own policy number

The same search with the condition `policy` is MC-55820713.

Expected: a passage of the claim form holds MC-55820713.

### 3. Search with another policy number

The same search with the condition `policy` is MC-00000000.

Expected: no passage.

## What proves it

> [!IMPORTANT]
> Steps 2 and 3 are a pair on one question. Step 2 fails when the form's field is not offered to the mapping: the
> document then has no `policy` and the condition finds nothing. Step 3 fails when the condition is ignored: the same
> passage step 1 finds with no condition comes back for another policy's number. Step 1 shows the passage is there to
> find, so step 3's empty answer is the condition's doing. Neither has been seen red: both passed on the first run.

## Details

| | |
|---|---|
| Services the run starts | None: the script calls the knowledge and files services of the running stack; no model is called |
| Script | `docs/usecases/kb-service/scripts/test-uc-1262-api.py`, 5 checks with its two sign-ins; passes on a local stack |
| File builders | `docs/usecases/kb-service/scripts/format_files.py` |
| Why the script is not beside this page | The runner looks for an api script only in the service folder the registry row names, and a page's own code tabs run only the SDK, command-line and MCP layers |
| What it leaves | Nothing: every name carries the run's own prefix and is deleted at the end, also when a step fails |
