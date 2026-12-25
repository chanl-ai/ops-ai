# A condition on a mapped detail field narrows a search

Status: draft.

| Use case | |
|---|---|
| Id | `uc-1224` |
| Area | Knowledge |
| Service | `kb-service` |
| Layers | api |
| Run it | `make usecase-test UC=uc-1224 LAYER=api` |

Short title: A condition on a mapped detail field narrows a search

## Story

As a builder at a bus operator, I want a knowledge base's settings to list the detail fields its sources map, so that
I can set a condition on one of them and narrow a search to one region.

## People

| Person | Role | Does what |
|---|---|---|
| The builder account | builder | Adds two sources that map a region and a product line, reads the base, searches with a condition |

## In this example

In this example we will add two sources of brake manuals to a base, one for the north depots and one for the south,
each mapping a region and a product line, read the fields the base offers, and search with a condition on the region. It assumes a local stack. Everything the run makes carries the run's own prefix and is deleted at the end.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | The base lists the detail fields its sources map, sorted and each once | api | 1 | 1 |
| S2 | A base with no mapped source lists none | api | 2 | 2 |
| S3 | A condition on a listed field narrows the search to the matching source | api | 3 | 3 |

## Preconditions

| Needs | How |
|---|---|
| A stack with the knowledge service | `make up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Add two push sources that map region and product line, then read the base | Its detail fields are product_line and region |
| 2 | Read a base whose source maps nothing | It lists no detail field |
| 3 | Search with no condition, then with region is north | Both manuals, then the north manual alone |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1224-api.py` | written |

## Non-vacuous check

Step 1 fails before the fix: the base always answered an empty list. The red service test is in
`services/kb-service/tests/test_base_settings.py`.
