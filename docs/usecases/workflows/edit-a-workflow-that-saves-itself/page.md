# Edit a workflow that saves itself and compare its versions

Status: draft. In this example, a builder edits a workflow that saves itself, publishes it past its problems and compares its versions. It assumes a signed-in builder on a stack the run starts.

| Use case | |
|---|---|
| Id | `uc-761` |
| Area | Workflows |
| Runs | sdk, cli, ui; console steps in `ui.mjs`; the sdk, cli scripts are still in console/scripts |
| Run it | `make usecase-test UC=uc-761` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | The console shows it | ui | 1 | see ui.mjs |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who edits the workflow | Builder | the `builder` profile |

## Before you start

The ui layer starts its own stack on the scripted model with platform sign-in and signs in on the login page. No real model is called.

## Steps

### 1. Read the checks

The numbered checks in ui.mjs carry the steps, in order, with the words each prints. This job moved here from its service folder as it was; its steps are unchanged.

## Gaps

None open.

## What proves it

> [!IMPORTANT]
> Each numbered check in ui.mjs fails when its part breaks; the first check of each file proves the setup the rest depend on.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no real model is called |
| Replaces | the old `uc-761` page and its ui script (moved as it was) |
