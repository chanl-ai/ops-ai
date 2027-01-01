# An app that starts with the stack syncs, changes and loses a page

Status: draft for review.

In this example we will connect Confluence on a local stack with no Atlassian account, bring one space into a
knowledge base, and watch an edit, a deleted page and a "slow down" answer reach the answers. The app is a fake that
starts with the stack and holds a small sample space; the plugin that reads it is the real one.

| Use case | |
|---|---|
| Id | `uc-1304` |
| Area | Knowledge |
| Runs | an API script; the console steps have no script yet |
| Run it | `make usecase-test UC=uc-1304 LAYER=api` |

## Who is in it

| Person | Role | Does what |
|---|---|---|
| A Security admin | Security | Allows the fake apps' addresses, through `make fake-apps` |
| The team admin | Admin | Is signed in to SharePoint by `make fake-apps`, and turns Confluence on |
| The knowledge owner | Builder | Adds the sources, syncs and searches |

## Before you start

| Needs | How |
|---|---|
| A stack with the fake apps | `make up`; `make health` lists `fakeapps` (`OPS_FAKEAPPS=off` leaves them out) |
| The apps set up | `make fake-apps`: it allows the addresses, signs SharePoint in for the team and prints Confluence's made-up address, email and token |
| The sample as it starts | `make fake-apps DO=reset` |

The sample space is the same in every fake app: the areas "Loan policies" and "Store operations", the folders Fees,
Travel and Opening hours, eight pages and one PDF attached to "Fees 2026". While the fakes run,
`graph.microsoft.com` and `login.microsoftonline.com` reach the fake from that machine.

## Steps

| # | Step | Expected |
|---|---|---|
| 1 | Open Apps as the team admin | SharePoint is Connected, Confluence is Available |
| 2 | Turn Confluence on and enter the printed address, email and token | Connected |
| 3 | Add a Confluence source, search the picker for "loan", pick "Loan policies", sync | Its five pages and the attachment are indexed; no page of "Store operations" is |
| 4 | Search the base for "late fee" | A passage says 25 dollars and links to the page in the fake |
| 5 | `make fake-apps APP=confluence DO=edit`, sync, search again | 30 dollars, not 25. Only "Fees 2026" was fetched |
| 6 | Add a source on "Store operations" and sync; `make fake-apps APP=confluence DO=delete`; sync a day later | "Opening hours, King Street" is gone from the source's list and from search |
| 7 | `make fake-apps APP=confluence DO=slow-down`, then sync | The run says it waits, then ends as success with no second request |

Confluence does not report deleted pages, so the sync finds one by listing the whole space, which it does once a day.
The script moves the source's last complete listing back a day in its own database instead of waiting.

## Details

| | |
|---|---|
| Services the run starts | the fake apps as the stack runs them (`python -m fake_apps`), tools service with the built-in plugins, and the knowledge, files and documents services; no model is called |
| API script | `docs/usecases/kb-service/scripts/test-uc-1304-api.py` |
| The fakes | `services/tools-service/scripts/fake_apps/`; the script changes them through their control route, as `make fake-apps` does |
