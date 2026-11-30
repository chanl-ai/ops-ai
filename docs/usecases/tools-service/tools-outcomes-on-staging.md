# Tools do what a person expects, checked on staging

Status: draft. Ids: `uc-980`, `uc-981`, `uc-982`, `uc-983`. Service: `tools-service`. Layers: api.

The tools use cases that run on a local stack check that a route answers and returns the right shape. These four
check the outcome a person needs, on the staging app, as the role accounts in the roles team: finding a tool by its
job, refreshing an imported API, trusting an app's state, and getting an address allowed. Each one is red on
staging today; each red is the outcome check, after sign-in and setup passed.

## Jobs

| # | Job | Id | Proved by | Today on staging |
|---|---|---|---|---|
| 1 | A builder describes a job ("how much money is in an account") and the directory lists the tool that does it | uc-980 | the tool's name is in the search result | red: one-word searches match, a sentence finds nothing |
| 2 | A builder re-imports the API behind a module: each operation is marked new, changed or unchanged, and an unchanged import is not refused | uc-981 | every operation carries a change state; the import answers 200 | red: operations carry no change state; the import answers 409 |
| 3 | An app shown as needing sign-in has no tool that answers through it, and an app whose test fails is not shown as connected | uc-982 | the shown state agrees with a test call and a read tool's try | red: the test bank is shown as needing sign-in while its search tool answers 200 |
| 4 | A team admin adds an app on an address not yet allowed: the refusal names Security, and Security has a request waiting | uc-983 | the address is listed as requested on the egress page | red: the refusal names Security; no request is made |

## Preconditions

| Needs | How |
|---|---|
| The staging role accounts | `~/.config/ops-ai/staging-roles.env` (`deploy/fly/role_accounts.py`); the scripts read it and print no value |
| The staging app | `OPS_USECASE_BASE_URL=https://<host>` and `OPS_USECASE_STAGING_HOST=<host>` |
| A test bank module and app in the roles team | made by the staging seed |

## Run

`OPS_USECASE_BASE_URL=https://<host> OPS_USECASE_STAGING_HOST=<host> make usecase-test UC=uc-980 LAYER=api`

The scripts write nothing except one discovery record (uc-981) and the test-call results the app keeps (uc-982).
uc-983 removes the app if the add ever succeeds.

## Gaps

| Gap | Section |
|---|---|
| Deleting a module an agent uses gives no warning and names no agent; needs a published module, which needs a Security approval outside the roles team | card: bugs-tools |
| A member's chat calling a read tool, then a write that waits for approval: staging's chat model is a fake that answers without tools | card: bugs-tools |
