# A signed-in role reads its own profile

Status: current. Id: `uc-958`. Service: `platform-service`. Layers: api.

A viewer and a builder each sign in and read `/v1/me`, which names the teams the person holds and the role in each.
The script changes nothing, so it is the first use case that runs on a deployed host: there it signs in as the staging
role accounts (`staging-roles.env`) through the harness, and on a local stack as the seeded dev people.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A viewer signs in and sees their own role in their team | api | 1 | 1 |
| S2 | A builder signs in and sees their own role in their team | api | 2 | 2 |
| S3 | A call with no sign-in cannot read a profile | api | 3 | 3 |

## Preconditions

| Needs | How |
|---|---|
| Local | PostgreSQL :5477 (`make db-up`); the script starts platform-service in dev on the run's database |
| Staging | `make usecase-test UC=uc-958 LAYER=api ENV=staging`; the role accounts in `~/.config/ops-ai/staging-roles.env` (`make seed-roles ENV=staging` makes missing ones) |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | The viewer signs in and reads their profile | 200, and the viewer role is held in a team |
| 2 | The builder signs in and reads their profile | 200, and the builder role is held in a team |
| 3 | A call with no credentials reads a profile | 401 |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `platform-service/scripts/test-uc-958-api.py` | passing |

## Non-vacuous check

`3 the profile route refuses a call with no credentials`: with sign-in off the route would answer 200 and the check
fails. `1` fails when a role account holds another role in its team (the role-accounts check reads the same fact).
