# A risk admin creates a project, makes the Policy library and asks both

Status: draft. Id: `uc-1000`. Service: `platform-service`. Layers: api.

Short title: A risk admin creates a project, makes the Policy library and asks both

## Story

As a second-line risk reviewer who holds `access.manage`, I want to save a project, give the team a corpus of its own
policies and ask questions of both, so that an answer about one project also draws on the team's standards.

## People

| Person | Role | Does what |
|---|---|---|
| Priya Shah | admin in Operations | Creates the project and the Policy library, adds a policy page, asks |
| James Richardson | builder in Operations (a member) | Asks about the project and is refused |

## In this example

In this example Priya saves a credit limit model as a risk project, makes the Policy library, adds a page on vendor
model changes, and asks who must be told when a vendor changes its model. It assumes the stack `make up` started with
`risk_area` on and saved projects (`OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored`), and the scripted model, which
returns the matching passages without writing an answer.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | Priya saves a project with its own knowledge base, and a retried create makes no second one | api | 1-2 | 2 |
| S2 | A second project with the same name is refused on the name field | api | 3 | 3 |
| S3 | Priya makes the Policy library and asks the project, and the answer cites the corpus page labelled Policy library | api | 4-6 | 6 |
| S4 | Asking from the Risk home reads the corpus alone | api | 7 | 7 |
| S5 | A member of the team is refused the project's Ask | api | 8 | 8 |
| S6 | An admin reaches every risk read, and a member none of them | api | 9-10 | 10 |
| S7 | Priya gives a new project to James, picked by name in New project, and the hub names him as owner | ui | 16 | 16 |
| S8 | Priya makes James the owner through the API; owning it opens nothing to him, and an owner outside the team is refused | api | 11-13 | 13 |

## Preconditions

| Needs | How |
|---|---|
| Local | PostgreSQL :5477 (`make db-up`); the stack `make up OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored` started |
| Staging | Not safe: risk projects have no delete yet, so the project and the page would stay |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Priya creates a model project with an id of her own | 201; its knowledge base is `kb_<id>`; residual is not rated |
| 2 | Priya sends the same create again | 200 with the same project |
| 3 | Priya creates another project with the same name in capitals | 409 `name_taken`, field `name` |
| 4 | Priya makes the Policy library | 201, or 200 when the team has one; state ready |
| 5 | Priya adds a page on vendor model changes to the Policy library | 201 |
| 6 | Priya asks the project who must be told when a vendor changes its model | 200; it read the project's base then the corpus; a citation has role corpus and label Policy library |
| 7 | Priya asks the same from the Risk home | 200; it read the corpus alone, with citations |
| 8 | James asks the project | 403 |
| 9 | Priya opens the portfolio, the project page and the Policy library | 200 each: the admin role holds every cell the risk routes check |
| 10 | James opens the same three | 403 each |
| 11 | Priya searches the owner options for James and creates a project with him as owner | 200 with James's user id; 201 with `ownerUserId` his |
| 12 | James opens that project's page | 403: the owner is a label and grants no access |
| 13 | Priya creates a project with an owner who is not in the team | 400, field `ownerUserId` |

The run deletes the policy page it added at the end, since the corpus is the team's and outlives the run.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `platform-service/scripts/test-uc-1000-api.py` | passing |

## Non-vacuous check

Step 6 fails when the project's Ask leaves out the corpus: with `risk_ask.py` changed to read only the project's base,
the run printed `FAIL 6 ... {'status': 200, 'read': ['kb_rp_5ps7br164sfd'], 'roles': []}` (2026-12-14). Step 3 fails
when a taken name answers the shared `conflict` code, as it did before the codes were split.
