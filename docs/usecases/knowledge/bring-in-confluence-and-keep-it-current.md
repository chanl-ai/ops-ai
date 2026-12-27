# Bring in Confluence and keep it current

Status: draft for review.

In this example we will connect a Confluence site on a local stack with no Atlassian account, bring one space and its
attachments into a knowledge base, and watch an edit, a deleted page, a revoked API token, a "slow down" answer and
one failed fetch reach the answers, then keep one page out with a rule and let it back in. The site is a fake that starts with the stack and holds a small sample; the plugin
that reads it is the real one.

| Use case | |
|---|---|
| Id | `uc-1312` |
| Area | Knowledge |
| Runs | an API script for steps 1 to 8b, an SDK script for steps 7b to 9, and a console script for steps 1 to 4 |
| Run it | `make usecase-test UC=uc-1312 LAYER=api`, and the same with `LAYER=sdk` or `LAYER=ui` |

## Who is in it

| Person | Role | Does what |
|---|---|---|
| A Security admin | Security | Allows the fake apps' addresses |
| The team admin | Admin | Turns Confluence on with the site's address, an account's email and its API token |
| The knowledge owner | Builder | Adds the sources, syncs and searches |

## Before you start

| Needs | How |
|---|---|
| A stack with the fake apps | `make up`; `make health` lists `fakeapps` (`OPS_FAKEAPPS=off` leaves them out) |
| The sample as it starts | `make fake-apps DO=reset` |
| The site's address, email and API token | `make fake-apps` prints them |

The sample is the same in every fake app. In Confluence the areas "Loan policies" and "Store operations" are spaces,
the folders Fees, Travel and Opening hours are parent pages, and the eight pages are pages, with one PDF attached to
"Fees 2026".

## Steps

| # | Step | Expected |
|---|---|---|
| 1 | As the team admin, turn Confluence on with the address, email and API token, and test the connection | Connected; the site saw the team's credential on every call |
| 2 | Add a Confluence source with attachments, search the picker for "loan" and pick "Loan policies" | Only that space is offered, and the source keeps it with its attachments |
| 3 | Sync, then search the base for "late fee" | Its five pages and the attachment are indexed, none of "Store operations"; a passage says 25 dollars and links to the page in Confluence |
| 3b | Search for what only the attached PDF says | A passage quotes the PDF |
| 4 | `make fake-apps APP=confluence DO=edit`, sync, search again | 30 dollars, not 25. Only "Fees 2026" was fetched |
| 5 | `make fake-apps APP=confluence DO=delete PAGE="Travel expenses"`; sync a day later | "Travel expenses" is gone from the source's list and from search |
| 6 | `make fake-apps APP=confluence DO=sign-out`, then sync | The run fails and says the site refused the connection's sign-in, the source waits for a reconnect, and the answers it had stay |
| 6b | Turn Confluence on again with the account's new API token, sync | The same connection tests as ok, the run ends as success and the source is healthy |
| 7 | `make fake-apps APP=confluence DO=slow-down`, then sync | The run says it waits, then ends as success with no second request |
| 7b | `make fake-apps APP=confluence DO=fail PAGE="Holiday closures"`, add a source on "Store operations" and sync | The other two pages are indexed and the run names "Holiday closures" as the one that failed |
| 7c | `make fake-apps DO=reset`, so the page answers again, then sync | The run ends as success, having fetched only "Holiday closures" |
| 8 | Put an exclude rule on the title "Holiday closures" and sync, then take the rule off and sync | The page leaves the list, then is back; the second sync reads no other page |
| 8b | Save the same rules again and sync | No page is read and none is removed |
| 9 | List the kinds a source can be | The website kind says how deep, how many pages and how fast a site is read when nothing is set, and the most each takes |

Confluence does not report a deleted page among its changes, so the sync finds one by listing the whole space, which
it does once a day. The script moves the source's last complete listing back a day in its own database instead of
waiting.

An API token does not expire by itself: `sign-out` revokes the account's token and makes a new one, which
`make fake-apps` prints, so the site refuses the one the team entered.

The check that fails when the behaviour breaks is step 4 paired with step 3: the same search must quote 25 dollars
before the edit and 30 after it, with one page fetched.

## Details

| | |
|---|---|
| Services the run starts | the fake apps as the stack runs them (`python -m fake_apps`), tools service with the built-in plugins, and the knowledge, files and documents services; no model is called |
| API script | `docs/usecases/kb-service/scripts/test-uc-1312-api.py` |
| SDK script | `docs/usecases/kb-service/scripts/test-uc-1312-sdk.py`: steps 7b to 9 with the Python SDK |
| Console script | `docs/usecases/kb-service/scripts/test-uc-1312-ui.mjs`: steps 1 to 4 in a headless browser at 1440 and 390 wide. Confluence starts off for the team. From a new base, the team admin opens Add data source > Connect an app, turns Confluence on with the address, email and API token, picks the one space in the same dialog and creates the source. Then, as a builder, the Items tab lists what the sync indexed, the Playground quotes the fee in a chunk before and after the edit, and the document opened from the Documents tab links to the page in Confluence |
| The fakes | `services/tools-service/scripts/fake_apps/`; the script changes them through their control route, as `make fake-apps` does |
