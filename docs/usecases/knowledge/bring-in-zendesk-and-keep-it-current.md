# Bring in Zendesk and keep it current

Status: draft for review.

In this example we will connect a Zendesk help centre on a local stack with no Zendesk account, bring one category
into a knowledge base, and watch an edit, a deleted article, an ended sign-in, a "slow down" answer and one failed
fetch reach the answers. The help centre is a fake that starts with the stack and holds a small sample; the plugin
that reads it is the real one.

| Use case | |
|---|---|
| Id | `uc-1313` |
| Area | Knowledge |
| Runs | an API script for every step, and a console script for steps 1 to 4 |
| Run it | `make usecase-test UC=uc-1313 LAYER=api`, `make usecase-test UC=uc-1313 LAYER=ui` |

## Who is in it

| Person | Role | Does what |
|---|---|---|
| A Security admin | Security | Allows the fake apps' addresses |
| The team admin | Admin | Adds the team's Zendesk client and signs the team in on the help centre's own sign-in page |
| The knowledge owner | Builder | Adds the sources, syncs and searches |

## Before you start

| Needs | How |
|---|---|
| A stack with the fake apps | `make up`; `make health` lists `fakeapps` (`OPS_FAKEAPPS=off` leaves them out) |
| The sample as it starts | `make fake-apps DO=reset` |

The sample is the same in every fake app. In Zendesk the areas "Loan policies" and "Store operations" are
categories, the folders Fees, Travel and Opening hours are sections, and the eight pages are articles, with one PDF
attached to "Fees 2026". "Fee waivers" is limited to a user segment, so only staff may read it.

## Steps

| # | Step | Expected |
|---|---|---|
| 1 | As the team admin, add the Zendesk client, turn Zendesk on and sign in | Connected; the help centre saw the team's sign-in on every call |
| 2 | Add a Zendesk source, search the picker for "loan" and pick "Loan policies" | Only that category is offered, and the source keeps it |
| 3 | Sync, then search the base for "late fee" | Its four articles and the attachment are indexed, none of "Store operations"; a passage says 25 dollars and links to the article in the help centre |
| 4 | `make fake-apps APP=zendesk DO=edit`, sync, search again | 30 dollars, not 25. Only "Fees 2026" was fetched |
| 5 | `make fake-apps APP=zendesk DO=delete PAGE="Travel expenses"`; sync a day later | "Travel expenses" is gone from the source's list and from search |
| 6 | `make fake-apps APP=zendesk DO=sign-out`, then sync | The run fails and says the help centre refused the connection's sign-in, the source waits for a reconnect, and the answers it had stay |
| 6b | Sign in again, run Test connection, sync | The run ends as success and the source is healthy |
| 7 | `make fake-apps APP=zendesk DO=slow-down`, then sync | The run says it waits, then ends as success with no second request |
| 7b | `make fake-apps APP=zendesk DO=fail PAGE="Holiday closures"`, add a source on "Store operations" and sync | The other two articles are indexed and the run names "Holiday closures" as the one that failed |
| 8 | Look for "Fee waivers" in the first source's list and in search | It is in neither, beside the articles that are |

Zendesk's export of changes does not report a deleted article, so the sync finds one by listing the whole category,
which it does once a day. The script moves the source's last complete listing back a day in its own database instead
of waiting.

The check that fails when the behaviour breaks is step 4 paired with step 3: the same search must quote 25 dollars
before the edit and 30 after it, with one article fetched.

## Details

| | |
|---|---|
| Services the run starts | the fake apps as the stack runs them (`python -m fake_apps`), tools service with the built-in plugins, and the knowledge, files and documents services; no model is called |
| API script | `docs/usecases/kb-service/scripts/test-uc-1313-api.py` |
| Console script | `docs/usecases/kb-service/scripts/test-uc-1313-ui.mjs`: steps 1 to 4 in a headless browser at 1440 and 390 wide. Zendesk starts off for the team, with its client added. From a new base, the team admin opens Add data source > Connect an app, turns Zendesk on, signs the team in on the help centre's own page, picks the one category in the same dialog and creates the source. Then, as a builder, the Items tab lists what the sync indexed, the Playground quotes the fee before and after the edit, and the document opened from the Documents tab links to the article at the help centre |
| The fakes | `services/tools-service/scripts/fake_apps/`; the script changes them through their control route, as `make fake-apps` does |
