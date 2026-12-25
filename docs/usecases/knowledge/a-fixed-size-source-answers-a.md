# A fixed-size source answers a question worded like a heading

Status: draft.

| Use case | |
|---|---|
| Id | `uc-1222` |
| Area | Knowledge |
| Service | `kb-service` |
| Layers | api |
| Run it | `make usecase-test UC=uc-1222 LAYER=api` |

Short title: A fixed-size source answers a question worded like a heading

## Story

As a builder at a bus operator, I want a maintenance manual split by fixed size to keep the words of its headings,
so that a mechanic who asks in a heading's words finds the passage under it.

## People

| Person | Role | Does what |
|---|---|---|
| The builder account | builder | Makes a fixed-size source, writes a manual into it, asks in the words of a heading |

## In this example

In this example we will split a short depot handbook by fixed size, so one passage runs over two headings, and ask a
question that uses only the words of a heading. It assumes a local stack. Everything the run makes carries the run's own prefix and is deleted at the end.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder makes a source that splits by fixed size and writes a manual into it | api | 1-2 | 2 |
| S2 | A question worded like a heading finds the passage that holds the paragraph under it | api | 3 | 3 |
| S3 | Every heading the passage runs over finds it | api | 4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| A stack with the knowledge service | `make up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Add a text source with the fixed-size split to a new base | Its steps hold the fixed-size split |
| 2 | Write a handbook with two headed sections into it | The page is indexed |
| 3 | Search for "brake inspection interval", words only the heading holds | A passage with the paragraph under that heading is found |
| 4 | Search for "tyre rotation schedule" | The passage with that heading's paragraph is found |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1222-api.py` | written |

## Non-vacuous check

Step 3 fails before the fix: a fixed-size passage indexed its own words only, and the paragraph under the heading
never says "inspection interval". The red package test is
`test_split.py::test_a_fixed_window_across_two_headings_holds_each_headings_words`.
