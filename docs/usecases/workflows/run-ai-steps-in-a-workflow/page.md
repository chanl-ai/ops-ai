# Run AI steps in a workflow

Status: draft. In this example, a builder publishes a dispute mail workflow of four AI steps that classify, summarise, extract and draft on the scripted model, and reads what each step did. It assumes a signed-in builder on a stack the run starts.

| Use case | |
|---|---|
| Id | `uc-262` |
| Area | Workflows |
| Runs | api, ui; console steps in `ui.mjs`; the api script is still in agents-service/scripts |
| Run it | `make usecase-test UC=uc-262` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | The console shows it | ui | 1 | see ui.mjs |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the workflow | Builder | the `builder` profile |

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
| Replaces | the old `uc-262` page and its ui script (moved as it was) |
