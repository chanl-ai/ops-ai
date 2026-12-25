# A base with Table rows on answers a fee question from one row

Status: draft.

| Use case | |
|---|---|
| Id | `uc-1221` |
| Area | Knowledge |
| Service | `kb-service` |
| Layers | api |
| Run it | `make usecase-test UC=uc-1221 LAYER=api` |

Short title: A base with Table rows on answers a fee question from one row

## Story

As a builder at a bank's payments desk, I want Table rows turned on for one knowledge base to stay on, so that a
question about one currency's wire fee is answered from that currency's row and not from the whole fee table.

## People

| Person | Role | Does what |
|---|---|---|
| The builder account | builder | Turns Table rows on for the base, adds a source with a fee table, asks about one fee |

## In this example

In this example we will turn Table rows on in a new knowledge base's settings, add a source to it, write a table of
wire fees into the source and ask for one currency's fee. It assumes a local stack whose install default for Table rows
is off, which is how every install starts. Everything the run makes carries the run's own prefix and is deleted at the
end.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder turns Table rows on for a base, and it still reads on after a reload | api | 1 | 1 |
| S2 | The base's next source splits tables by row | api | 2 | 2 |
| S3 | A question about one currency's fee is answered by that row alone | api | 3-4 | 4 |

## Preconditions

| Needs | How |
|---|---|
| A stack with the knowledge service | `make up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Save the base's source defaults with Table rows on, then read the base | The steps read back with table rows |
| 2 | Add a text source to the base | Its split steps hold table rows |
| 3 | Write a page with a table of three wire fees into the source | The page is indexed |
| 4 | Search the base for the fee of one currency | The first passage holds that row's fee and no other row's fee |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `kb-service/scripts/test-uc-1221-api.py` | written |

## Non-vacuous check

Step 1 fails before the fix: the base read back the steps without table rows, and step 4 then finds both fees in one
passage. The red service test is in `services/kb-service/tests/test_table_rows_default.py`.
