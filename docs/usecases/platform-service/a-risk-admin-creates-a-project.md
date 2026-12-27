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
| S9 | Priya renames the project and gives it to James; a save from an old revision is refused; each save is in the audit log; a builder cannot edit | api | 18-22 | 21 |
| S10 | Priya renames the project from its page and sends it for sign-off: the send asks first, shows a refusal in the dialog, opens one review for two presses, and the button then says why it is off | ui | 23-25 | 24 |
| S11 | An edit onto a name another project holds, an owner outside the team or a kind without its agent is refused and saves nothing; a save that changes nothing keeps the revision and writes no audit entry | api | 26-29 | 29 |
| S12 | On sample data, and for a member without AI Risk at 1440 and 390, the project page offers neither Edit project nor Request sign-off | ui | 30-31 | 30 |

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
| 18 | Priya renames the project of step 1, sending the revision she read | 200; the saved project at revision 1, with the same knowledge base |
| 19 | Priya gives it to James, sending revision 1 | 200; `ownerUserId` is James's, revision 2 |
| 20 | Priya saves a name again from revision 0 | 409 `stale_revision`, `details.revision` 2; the project still has the name of step 18 |
| 21 | Priya reads the audit log for `risk_project.updated` on the project | One entry for each save of steps 18 and 19, holding the old and the new name |
| 22 | James edits the project | 403; the project reads back as step 19 left it |
| 23 | Priya opens Edit project on an assessed project's page, renames it and saves | The page shows the new name |
| 24 | Priya presses Request sign-off, confirms while the route refuses, then confirms twice at once | Nothing is sent before the confirm; the refusal shows in the dialog, which stays open; the two presses send one review id |
| 25 | Priya reopens the page | Request sign-off is disabled and its tooltip says a sign-off is already waiting |
| 26 | Priya renames the project of step 1 to step 11's project's name in capitals | 409 `name_taken`, field `name`; the project reads back as step 19 left it |
| 27 | Priya makes someone outside the team its owner | 400, field `ownerUserId`; nothing saved |
| 28 | Priya changes its kind to agent without naming an agent | 400, field `subject`; nothing saved |
| 29 | Priya saves the values it already has, from revision 2 | 200 at revision 2; still two `risk_project.updated` entries |
| 30 | Priya opens the assessed project's page while its reply says sample data | The page is marked Sample data and offers neither Edit project nor Request sign-off |
| 31 | A member of the team without AI Risk opens the same page at 1440 and at 390 | No project page, no Edit project and no Request sign-off at either width |

Steps 14 to 17 are in the console script of this use case.

The run deletes the policy page it added at the end, since the corpus is the team's and outlives the run.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| api | `platform-service/scripts/test-uc-1000-api.py` | passing |

## Non-vacuous check

Step 6 fails when the project's Ask leaves out the corpus: with `risk_ask.py` changed to read only the project's base,
the run printed `FAIL 6 ... {'status': 200, 'read': ['kb_rp_5ps7br164sfd'], 'roles': []}` (2026-12-14). Step 3 fails
when a taken name answers the shared `conflict` code, as it did before the codes were split.

Step 28 fails when the edit skips the kind and subject check: with that check in `risk_projects.py` turned off, the run
printed `FAIL 28 ... "kind":"agent","subject":null ... "revision":3` (2026-12-22). Step 29 fails when a save with no change is
written anyway: with the unchanged-save return removed, it printed `FAIL 29 ... 'entries': 3`. Steps 30 and 31 were not
seen red: a sample project's page and a refused member's page draw no header actions at all, so removing the
buttons' own gate changes nothing on screen.
