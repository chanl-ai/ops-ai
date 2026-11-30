# A key at its spending cap refuses the call that could pass it

Status: passing. Id: `uc-955`. Service: `models-service`. Layers: api.

Short title: A key at its spending cap refuses the call that could pass it

A service's model key has a budget. A call that could take the key past it is refused before the provider is called,
so two calls in flight at the same moment cannot both pass a budget that fits one. A call is held at the most it can
use: its prompt and the reply limit the caller sent (4,096 tokens when none is sent).

## People

| Person | Role | Does what |
|---|---|---|
| A workflow | a service on its own model key | calls the model on a key with a small budget |

## In this example

In this example a key's budget is three and a half calls' worth of a call that asks for one reply token. It assumes
the run's scripted model has a price.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A service's call that could pass the key's budget is refused up front, and calls that fit keep being answered | api | 1-4 | 2 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | The service calls `bank-standard` with a reply limit of one token on a key whose budget is 3.5 such calls | 200 |
| 2 | It calls again with no reply limit | 429 `key_budget_exhausted`: held at the 4,096-token default, the call could pass the budget |
| 3 | It reads its call log | One row `ok` costing one call and one row `denied` costing nothing |
| 4 | It makes two more calls with the reply limit of one token | Both 200: each call's hold is freed when it settles |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `models-service/scripts/test-uc-955-api.py` | written |

## Non-vacuous check

`2 a call with no reply limit could pass the budget and is refused before the provider is called` fails on develop
before the hold: the call is answered 200 because only what was already spent is compared with the budget. Step 4 fails
if a settled call leaves its hold behind.
