# Try a source's settings on one document before saving

Status: current. Id: `uc-1402`. Service: `kb-service`. Layers: api, sdk, ui.

Short title: Try settings on one document

## Story

As a builder, I want to see what other cleaning and split settings would make of one document, so that I do not save a
setting, wait for every document to be split again and only then find that it cut the text in the wrong place.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Tries settings on one document of a source, then saves them |

## In this example

In this example we will push one help page with a menu above it to a source, try the source with the menu removed and
fixed-size chunks, save the same settings, and compare the document's chunks with what was shown.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder sees the chunks as they are and as they would be, and what cleaning would remove | api | 1 | 1 |
| S2 | What was shown is what the save makes | api | 2 | 2 |
| S3 | A builder sees the removed text in its place in the document | api | 3 | 3 |
| S4 | Settings that cannot be saved cannot be tried | api | 4 | 4 |
| S5 | A developer does the same from Python and TypeScript | sdk | 5-6 | 6 |
| S6 | A builder sees the difference on the source's settings page before saving | ui | 7-10 | 8 |
| S7 | Anyone who may read a document sees what cleaning removed from it | ui | 11 | 11 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The api layer: the local stack | `make up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | `POST /v1/sources/{id}/preview-split` with the document, `cleaning.furniture` on and a `fixed` split | `now` holds the document's chunks as they are, `then` other ones, `removed` names the menu with the rule `furniture`; the source's settings and the document's chunks are as they were |
| 2 | Save the same settings, wait for the rebuild, and preview them again | The document's chunks are the ones step 1 showed in `then`; the second preview says `same` |
| 3 | `GET /v1/items/{id}/text`, then with `removed=true` | The first leaves the menu out and counts one removed part; the second shows it, marked `removed` with its rule |
| 4 | Preview a chunk size below the smallest allowed, then save it | Both are refused with `invalid_settings` and the same message |
| 5 | Python: preview the settings of step 1 | Fewer chunks than now, and the menu named as removed |
| 6 | TypeScript: preview the settings of step 1 | The same reply as from Python |
| 7 | Data Gateway > the source > Settings: turn on Remove page furniture and set Split to Fixed size | Preview appears beside Save, and both settings are marked Changed |
| 8 | Press Preview | A sheet opens on the source's document: how many chunks instead of how many, their average size, and the lists Now and With your changes, with the new, shorter and changed chunks marked |
| 9 | Open Text | The menu is struck out with Page furniture and new; the source's settings and the document's chunks are as they were |
| 10 | Change only Table rows on a page with no table, and press Preview | This document stays the same |
| 11 | Save the settings of step 7, open the document and turn on Show removed text | The document has the number of chunks step 8 showed; the menu is absent, then shown struck out with its rule |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1402-api.py` | steps 1 to 4; passes on a local stack |
| sdk | `kb-service/scripts/test-uc-1402-sdk.py` | steps 5 and 6; passes on a local stack |
| ui | `kb-service/scripts/test-uc-1402-ui.mjs` | steps 7 to 11, at 1440 and 390 wide; passes on a local stack |

## Non-vacuous check

Step 2 compares the preview with what the save stored: a preview that splits by any other code or settings fails it.
