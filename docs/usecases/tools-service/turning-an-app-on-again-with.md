# Turning an app on again with each person signing in applies it

Status: current. Id: `uc-954`. Service: `tools-service` with platform-service. Layers: api.
Guide: `docs/guide/plugins.md`, Several accounts of one app.

## Story

As a team admin, I want saving an app's turn-on with "each person signs in" to change how its account signs in, so that
my people are asked to connect their own login and no call uses the team's.

## People

| Person | Role | Does what |
|---|---|---|
| Priya Shah | team admin | Turns Salesforce on for the team, then saves its turn-on again with each person signing in |
| Maya Okafor | member | Has not signed in to Salesforce herself |

## In this example

Priya turns Salesforce on as the team's shared login. She then saves the same turn-on again, choosing that each person
signs in. The save used to answer 200 and leave the account on the team's login.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | An admin saves the turn-on again with each person signing in, and the account reads that way and runs no call as the team | api | 1-3 | 2 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| Plugins | The Salesforce plugin built into ops-ai, or the `ops-ai-plugins` repository beside it |
| Fakes | `docs/usecases/lib/fake_salesforce.py`, through `docs/usecases/lib/several_accounts.py` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Priya turns Salesforce on as Retail org, the team's shared login | The account's row reads `team` |
| 2 | Priya saves the turn-on again with `signIn` person | The save answers 200 and the row reads `person` |
| 3 | A call acting for Maya, who has not signed in, names Retail org | It answers `CONNECTION_NOT_LINKED` and the fake sees no query |

## What would make a step pass with the code broken

| Step | Guard against a vacuous pass |
|---|---|
| 2 | With `PluginAccounts.switch` ignoring `signIn` on a second turn-on, the row still reads `team` |
| 3 | With the account still on the team's login, the call runs as the team and the fake sees a query |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `tools-service/scripts/test-uc-954-api.py` | written |

## Non-vacuous check

Step 2 fails on the code before the fix (the row reads `team`); the same case runs in
`services/tools-service/tests/test_app_sign_in_change.py`.
