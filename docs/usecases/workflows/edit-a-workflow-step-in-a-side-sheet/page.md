# Edit a workflow step in a side sheet

Status: draft. In this example, a builder edits a wire-fraud workflow: a step opens in a sheet beside the canvas that leaves it usable, and steps are added from a tabbed panel with a search. It assumes a signed-in builder on a stack the run starts.

| Use case | |
|---|---|
| Id | `uc-122` |
| Area | Workflows |
| Runs | ui |
| Run it | `make usecase-test UC=uc-122` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | The console shows it | ui | 1 | see ui.mjs |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the workflow | Builder | the `builder` profile |

## Before you start

The ui layer starts its own stack on the scripted model with platform sign-in and signs in on the login page. No model is called.

## Steps

### 1. Read the checks

The numbered checks in ui.mjs carry the steps, in order, with the words each prints. This job moved here from its service folder as it was; its steps are unchanged.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Picking a step with the mouse after typing in the Add step search adds nothing and closes the panel (card: bugs-workflows) | 1 | Console | Pressing Enter on the same step adds it, and a click with no search typed adds it | `apps/console/src/components/workflows/definition-editor/step-list.tsx:84` |

## What proves it

> [!IMPORTANT]
> Each numbered check in ui.mjs fails when its part breaks; the first check of each file proves the setup the rest depend on.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no model is called |
| Replaces | the old `uc-122` page and its script |
