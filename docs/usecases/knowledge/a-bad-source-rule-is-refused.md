# A bad source rule is refused and the source still syncs

Status: draft.

| Use case | |
|---|---|
| Id | `uc-1220` |
| Area | Knowledge |
| Service | `kb-service` |
| Layers | api |
| Run it | `make usecase-test UC=uc-1220 LAYER=api` |

Short title: A bad source rule is refused and the source still syncs

## Story

As a builder at a bus operator, I want a source rule I mistyped to be refused when I save it, so that the next sync
does not fail on it or take every document out of the knowledge base.

## People

| Person | Role | Does what |
|---|---|---|
| The builder account | builder | Saves three rules nobody could apply, reads the source, syncs it, then saves a real rule |

## In this example

In this example we will try to save a rule with a date that is not a date, one with a size that is not a size and an
exclude rule with an empty title, then sync the source and save a rule that works. It assumes a local stack. Everything the run makes carries the run's own prefix and is deleted at the end.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder who saves a rule with a bad date, a bad size or an empty value is told which field is wrong | api | 1 | 1 |
| S2 | Nothing of a refused save is kept | api | 2 | 2 |
| S3 | The source still syncs and its document still answers | api | 3 | 3 |
| S4 | A rule with a real value is saved | api | 4 | 4 |
| S5 | A rule on a word of a document's title leaves it out, though its file name has another | api | 5 | 5 |

## Preconditions

| Needs | How |
|---|---|
| A stack with the knowledge service | `make up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Save an exclude rule with "next week" as a date, then "big" as a size, then an empty title | Each is refused with `invalid_settings`, and the message names the field |
| 2 | Read the source | It holds no rule |
| 3 | Sync the source, wait for the run to end, then search the base | The run ends in success and the document is found |
| 4 | Save an exclude rule on titles containing "draft" | The rule is saved |
| 5 | Save an exclude rule on "hours", a word of the title "Gate hours" of the document named "gate", and sync | The run counts one document left out and its log names the rule; the source lists none |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1220-api.py` | written |

## Non-vacuous check

Step 1 fails before the fix: each save answered 200 and the rule was kept, so step 2 fails too. The red service test
is in `services/kb-service/tests/test_source_settings.py`.
