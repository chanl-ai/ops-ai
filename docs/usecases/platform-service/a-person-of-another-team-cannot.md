# A person of another team cannot read this team's knowledge or tools

Status: draft. Id: `uc-987`. Service: `platform-service`. Layers: api.

Short title: A person of another team cannot read this team's knowledge or tools

## Story

As a team admin, I want another team's people kept out of my team's knowledge and tools, even an admin of theirs, so
that what my team writes is read only by my team.

## People

| Person | Role | Does what |
|---|---|---|
| Builder of the roles team | builder | Makes a knowledge base |
| Viewer of the roles team | viewer | Reads the base and the team's tools |
| Admin of the second roles team | admin | Tries to read the base and the tools, in their own team and by naming the first |

## In this example

In this example a lending team's builder makes a base of loan policies, and the admin of a second team tries to read
it. It assumes two teams with role accounts: on a local stack the dev seed's Operations and Security teams, on staging
the two roles teams in `staging-roles.env`.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A viewer of the team reads the team's base and tools | api | 2, 3, 6 | 3 |
| S2 | The other team's admin does not find the base from their own team | api | 1, 4 | 4 |
| S3 | The other team's admin naming this team is refused, for the base and the tools | api | 5, 7 | 5 |

## Preconditions

| Needs | How |
|---|---|
| Local | PostgreSQL :5477 (`make db-up`); the stack `make up` started |
| Staging | `make usecase-test UC=uc-987 LAYER=api ENV=staging`; both roles teams' accounts in `~/.config/ops-ai/staging-roles.env` (`make seed-roles ENV=staging` makes missing ones) |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | The second team's admin signs in | Their team is not this one |
| 2 | The builder makes a knowledge base | 201 |
| 3 | A viewer of the same team reads it | 200 |
| 4 | The second team's admin reads it, acting in their own team | 404 |
| 5 | The second team's admin reads it, naming this team | 403 |
| 6 | A viewer of the team lists its tools | 200 |
| 7 | The second team's admin lists this team's tools, naming this team | 403 |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `platform-service/scripts/test-uc-987-api.py` | passing |

## Non-vacuous check

`5` and `7` fail if a sign-in may act in a team it is not a member of: the route would answer 200. Steps 3 and 6 show
the same reads answer 200 for the team's own viewer, so a refusal of every call would fail them. Run with a workspace
admin (`everyTeam`) as the other team's person, 5 and 7 answered 200 and failed. On staging before the
second team was seeded, step 1 failed with no account for it, before anything was written.
