# Archive and restore a workflow

Status: draft. In this example, a builder archives a workflow they no longer need: it starts no run, leaves both lists with its runs kept, and restoring it serves its live version again. It assumes a signed-in builder on a stack the run starts.

| Use case | |
|---|---|
| Id | `uc-252` |
| Area | Workflows |
| Runs | api, ui |
| Run it | `make usecase-test UC=uc-252` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder archives and restores a workflow through the routes | api | 1 | see api.py |
| S2 | The same in the console | ui | 2 | see ui.mjs |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the workflow | Builder | the `builder` profile |

## Before you start

The api layer signs in as the builder on the stack `make up` started and makes its own workflow, which the run archives. The ui layer starts its own stack on the scripted model with platform sign-in and signs in on the login page. No model is called.

## Steps

### 1. Read the checks

The numbered checks in api.py and ui.mjs carry the steps, in order, with the words each prints. This job moved here from its service folder as it was; its steps are unchanged.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Restore an archived workflow from the SDKs and the command line (card: bugs-agents) | 1 | Python, TypeScript, CLI | There is an `archive` call and command and no `restore` | `sdk/python/src/ops_ai/_workflows.py:224`, `sdk/typescript/src/workflows.ts:166` |

## What proves it

> [!IMPORTANT]
> Each numbered check in api.py and ui.mjs fails when its part breaks; the first check of each file proves the setup the rest depend on.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no model is called |
| Replaces | the old `uc-252` page and its two scripts |
