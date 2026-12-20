# An existing knowledge base re-indexes in a run a person can follow, and answers keep working

Status: draft. Id: `uc-1009`. Service: `kb-service`. Layers: api, ui. Deployed: safe.

Short title: An existing knowledge base re-indexes in a run a person can follow and answers keep working

## Story

As a builder, I want turning on Table rows for a knowledge base that was built without them to rebuild its documents in a
run I can open and watch, and the base to keep answering with a cited passage while the run goes and after it ends, so
that I can change how a base is split without taking it offline or wondering whether anything happened.

## People

| Person | Role | Does what |
|---|---|---|
| Maya | builder | Writes a mortgage servicing handbook into a base split at headings, turns Table rows on, follows the run and asks the base a question before, during and after |
| Sam | admin | Deletes the handbook's files in Files once the base is gone (api layer) |

## In this example

In this example we will write three handbook pages into a Search only base whose source splits at headings with no table
rows, one of them holding a late fee table, and ask which late fee an FHA loan pays. Maya then turns Table rows on for the
source, follows the rebuild run it starts, and asks again. It runs on the target stack's kb-service and files-service and
makes no model answer: the base is Search only, so each question is one search.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A base split without table rows answers with a cited passage | api | 1 | 1 |
| S2 | Turning Table rows on starts a rebuild run for every document, and saving the same settings again starts none | api | 2, 3 | 2 |
| S3 | A question asked right after the save and while the run is going is answered with a cited passage | api | 4 | 4 |
| S4 | The run ends done, with every document rebuilt, and is listed in the source's sync history | api | 5, 6 | 5 |
| S5 | After the run the answer still cites the FHA fee, and the late fee table is now one passage per row | api | 7 | 7 |
| S6 | The settings page shows the rebuild, the run opens from it, and the run page reads Done with every document rebuilt, at 1440 and 390 | ui | 8, 9, 10 | 9 |

## Preconditions

| Needs | How |
|---|---|
| The stack, with a builder and an admin person in the walk team | `make up` (locally) or the staging walk team |
| Names it makes | The base, its source and the three handbook pages, each named with the run's prefix, and each page ends with an edition line holding it, since Files keeps one copy of identical bytes per team; the run deletes the source and the base, then the pages' files in Files |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Maya makes a Search only base and a typed-text source, takes Table rows out of the source's steps while it is empty, writes the three pages, waits for each to index, and asks "late fees FHA" | The source's save starts no run (nothing was built yet). Every page is `indexed`. A returned passage is the late fee page, names its version, and says FHA pays 4 percent of the payment |
| 2 | Maya turns Table rows on for the source (`PATCH /v1/sources/{id}` with the steps plus `table_rows`) | The answer carries a run: trigger `settings`, status `running`, and `counts.total` 3, one for each page |
| 3 | Maya saves the same steps again | The answer carries no run (`rebuild` is null): a save that changes nothing rebuilds nothing |
| 4 | Maya asks "late fees FHA" right after the save, and again each time she looks at the run, until it ends | Every answer holds a cited passage: the late fee page, its version, FHA at 4 percent of the payment. Any returned passage counts, since once the table is a piece for each row the FHA row sits beside the other rows |
| 5 | Maya reads the run (`GET /v1/sync-runs/{id}`) until it stops running | It ends `success` with `finishedAt` set: `checked`, `rebuilt` and `total` are 3, none failed or skipped |
| 6 | Maya lists the source's runs (`GET /v1/sources/{id}/runs`) | The same run is listed with trigger `settings` and the same counts: the person who opens Sync history finds it |
| 7 | Maya asks again once the run is over, and opens the late fee page | The answer cites the FHA row and its 4 percent. The page is built under the source's current settings, and holds more pieces than before: the table is a piece for each row |
| 7b | Maya deletes the source and the base, then Sam deletes the three pages' files in Files | 204 for each file, not 409 "in use": nothing stays behind on a deployed host |
| 8 | In the console, Maya opens the source's Settings, finds Table rows off, turns it on and saves | The page says "Saving rebuilds 3 items in the background" and offers Open Sync history. At 1440 and 390 it does not scroll sideways |
| 9 | Maya follows Open Sync history | The run opens on its own page: trigger "Settings changed", status Done, "To rebuild" 3 and "Rebuilt" 3. At 1440 and 390 it does not scroll sideways |
| 10 | Maya reads the base's answer through the search route again, with the run page still open | The answer is still a cited passage, and the console shows no page error |
| 10b | The source and the base are deleted, then the pages' files in Files | 204 for each, not 409 "in use": nothing stays behind on a deployed host |

The ui layer asks through the search route and not the Test sheet. The Test sheet posts to the base's `query` route, which
a deployed-host run may not call because it can make a model write an answer; the search route returns the same passages.

Not proved here: how good the answers are before and after on a real model, and the rebuild's time for the 48 document
sample base. The answer to the first sits with the answer quality card; the time is measured by
`services/kb-service/experiments/sample_base/proof.py`. A rebuild of three small pages ends in a moment, so no step waits
for the run to be `running`: step 4 asks right after the save, which is the earliest a person can, and again on every look
until the run ends.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1009-api.py` | written, not yet run |
| ui | `kb-service/scripts/test-uc-1009-ui.mjs` | written, not yet run |

## Non-vacuous check

Step 2 is the check that fails when no run started. It reads the run out of the save's own answer, never "the newest run
in the list", so a source whose settings did not change (a pass over current sources starts no run) answers `rebuild`
null and the step fails with that answer. Step 3 is its pair: the same save, repeated, must start no run, so a service that
starts a run on every save fails there. Step 4 fails when a question asked while the run goes returns no cited passage.

Not yet run, so not yet seen red or green. Before this page is marked passing: run the api script once with step 2's save
sending `steps` alone (no table rows), which changes nothing; step 2 must fail with `{}` and step 3 still pass. Then run
both layers as written, on the box.
