# An agent finds a workflow and runs it

Status: draft. In this example, a builder gives an agent the search_tools tool; the agent finds a workflow by search, runs it, and its own agent step answers by the schema the workflow asked for. It assumes a builder, an agent with search_tools and a published workflow, on the scripted model.

| Use case | |
|---|---|
| Id | `uc-084` |
| Area | Workflows |
| Runs | api, ui |
| Run it | `make usecase-test UC=uc-084` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | An agent finds a workflow with search_tools and runs it; its agent step answers by schema | api | 1-n | see api.py |
| S2 | The same read from the console | ui | 1-n | see ui.mjs |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds and starts the workflows | Builder | the `builder` profile |

## Before you start

The ui layer starts its own stack on the scripted model and signs in on the login page; the api layer, where there is one, starts what it needs. No real model is called.

## Steps

### 1. Read the checks

The numbered checks in the scripts carry the steps, in order, with the words each prints. This job moved here from its service folder as it was; its steps are unchanged.

## What proves it

> [!IMPORTANT]
> Each numbered check in api.py and ui.mjs fails when its part breaks; the first check of each file proves the setup the rest depend on.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no real model is called |
| Replaces | the old uc-084 scripts (moved as they were). uc-124, uc-568 and uc-620 are other document-step scripts still in their service folders. |
