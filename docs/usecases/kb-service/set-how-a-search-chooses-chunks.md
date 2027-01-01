# Set how a search chooses chunks and says nothing answers

Status: current. Id: `uc-1401`. Service: `kb-service`. Layers: api, sdk, cli.

Short title: Choose chunks, and say when nothing answers

## Story

As a builder, I want to set how many chunks of one document a search returns and how good a chunk must be to answer,
so that one long document does not crowd out the rest and a weak match is never taken for an answer.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Sets the search settings of his knowledge base and searches it |

## In this example

In this example we will make a base with one document of several loan cases and one of branch hours, change its search
settings, and ask it the same question before and after. The base searches by keyword with rerank off, so no model
decides an outcome, and its source defaults keep short sections apart (`joinSections` off), so each loan case is a
chunk of its own.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder sets how many chunks one document may give | api | 1-2 | 2 |
| S2 | A search says when nothing answers, and the builder sets how strict that is | api | 3-4 | 4 |
| S3 | A setting out of range is refused by name | api | 5 | 5 |
| S4 | A developer does the same from Python | sdk | 6-7 | 6 |
| S5 | A developer does the same from TypeScript | sdk | 8 | 8 |
| S6 | A builder does the same from the command line | cli | 9-12 | 10 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| The api layer: the local stack | `make up` |

## Settings

| Setting (`retrieval`) | CLI option of `opsai kb set` | Range | Default |
|---|---|---|---|
| `chunksPerDocument` | `--chunks-per-document` | 1 to 5 | 3 |
| `rerankThreshold` | `--rank-floor` | 0 to 10 | 1 |
| `answerThreshold` | `--answer-keyword-floor` | 0 to 1 | 0.65 |
| `answerMeaningThreshold` | `--answer-meaning-floor` | 0 to 1 | 0.45 |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Make a knowledge base and read its search settings | The four settings have the defaults above |
| 2 | Search for words in all six sections of one document, then set `chunksPerDocument` to 1 and to 5 | Three chunks, then one, then five |
| 3 | Ask a question the base answers, then one its chunks only match weakly | `noAnswer` is false, then true; the weak chunk is still returned |
| 4 | Raise `answerThreshold` to 0.9 and ask the first question again | The same chunks, and `noAnswer` is now true |
| 5 | Set each of the four settings below and above its range | Each is refused with `invalid_settings` and a message naming the setting; the saved settings stay as they were |
| 6 | Python: set two chunks a document, search, raise the answer floor, search again | Two chunks each time; `noAnswer` is false, then true |
| 7 | Python: set six chunks a document | `BadRequest` with code `invalid_settings`, naming `chunksPerDocument` |
| 8 | TypeScript: steps 6 and 7 | The same outcomes |
| 9 | CLI: `opsai kb set <kb>` with all four options, then `opsai kb show <kb>` | The base shows the four values |
| 10 | CLI: search, raise `--answer-keyword-floor` to 0.9, search again | Two chunks each time; the first reply has no `noAnswer`, the second has it true |
| 11 | CLI: give each option a value above its range | The service's refusal is printed and the command exits non-zero |
| 12 | CLI: `opsai kb set -h` | Each option names its limits |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1401-api.py` | steps 1 to 5; passes on a local stack |
| sdk | `kb-service/scripts/test-uc-1401-sdk.py` | steps 6 to 8; passes on a local stack |
| cli | `kb-service/scripts/test-uc-1401-cli.py` | steps 9 to 12; passes on a local stack |

`rerankThreshold` and `answerMeaningThreshold` are checked here for their range and for being saved. What they do to a
search needs a model's scores, so no step here shows it.

## Non-vacuous check

Step 4 asks one question twice and changes only the answer floor: a search that never says nothing answers fails it.
Step 2 fails when a search ignores the limit on chunks of one document.
