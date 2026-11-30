# A run always ends with a clear outcome

Status: draft. In this example, a builder at a bank's operations desk sees that every workflow run ends with a clear outcome. A run nothing is working on shows Stuck with the reason and a Retry, and an email whose run will not start is set aside with Run again. It assumes a builder, the stack's worker and the mail intake of the sample team.

| Use case | |
|---|---|
| Id | `uc-567` |
| Area | Workflows |
| Runs | api, ui |
| Run it | `make usecase-test UC=uc-567` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A run nothing works on shows Stuck with its reason and Retry; an email whose run will not start is set aside with Run again | api | 1-n | see api.py |
| S2 | The same on the run page and the mailbox page | ui | 1-n | see ui.mjs |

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
| Replaces | the old uc-567 scripts (moved as they were). uc-763, uc-115, uc-123, uc-141, uc-508 and uc-477 are other run-outcome scripts still in their service folders. |
