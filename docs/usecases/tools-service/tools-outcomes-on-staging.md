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
| 4 | A team admin adds an app on an address not yet allowed: the answer says it waits for Security, and Security has one request waiting in Human Tasks | uc-983 | 202 `{heldFor: security, host, runKey}`; a second add waits on the same task; the task reads pending for that host | red: 400 egress_denied names Security; no request is made |

## Preconditions

| Needs | How |
|---|---|
| The staging role accounts | `~/.config/ops-ai/staging-roles.env` (`deploy/fly/role_accounts.py`); the scripts read it and print no value |
| The staging app | `OPS_USECASE_BASE_URL=https://<host>` and `OPS_USECASE_STAGING_HOST=<host>` |
| A test bank module and app in the roles team | made by the staging seed |

## Run

`OPS_USECASE_BASE_URL=https://<host> OPS_USECASE_STAGING_HOST=<host> make usecase-test UC=uc-980 LAYER=api`

uc-980 only reads. uc-981 sends an import for operations the module already holds, which appends nothing, and each
discovery it reads is kept by the app for 24 hours. uc-982 runs each account's test call, which writes the app's
health and state as the Test button does, and changes no app. uc-983 is not marked safe for a deployed host: it
needs a Security account to read and reject the request, the staging role accounts have none (`ROLES` in
`deploy/fly/role_accounts.py` is admin, builder, approver, viewer, chat_user), and Security sits outside the roles
team. It runs on a local stack, where `client("agents", "security", run)` signs in the dev Security admin, and
rejects the request it made in a `finally`.

## Expected reds on staging (product, not script)

| Case | Step | Where | Evidence |
|---|---|---|---|
| uc-980 | the three sentence searches find no tool | `services/agents-service/src/ops_agents/api/routers/tool_catalog.py:279` matches the whole search text as one substring of title, name, app and description | `GET /v1/tools?search=balance` lists get_account; `search=how much money is in an account` answers `total: 0` |
| uc-981 | each operation says new, changed or unchanged | a discovery's operations carry only `added` (`services/tools-service/src/ops_tools/modules/routes.py:171`); no `change` is produced | every row's `change` reads `None` |
| uc-981 | importing operations the module holds is not refused | `services/tools-service/src/ops_tools/modules/service.py:3285` raises Conflict (409) when every chosen operation is already in the module | the import answers 409, not 200 |
| uc-982 | the test bank is not shown as needing sign-in while its tool answers | `services/tools-service/src/ops_tools/apps.py:1423` shows needs_sign_in from the card's state while `executor.py:398` signs in through the team account | the try's log reads `Signed in through the account con_...` |

## Gaps

| Gap | Section |
|---|---|
| Deleting a module an agent uses gives no warning and names no agent; needs a published module, which needs a Security approval outside the roles team | card: bugs-tools |
| A member's chat calling a read tool, then a write that waits for approval: staging's chat model is a fake that answers without tools | card: bugs-tools |
