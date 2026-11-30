# Fork, wait and fan out in a workflow

Status: draft. In this example, a builder at a bank's levy desk publishes workflows that fork into two checks and join them, wait for a time or a date, remind a person about a review nobody decided, and open one case workflow per person on a list. It assumes a builder and an approver in one team, and the stack's own worker.

| Use case | |
|---|---|
| Id | `uc-400` |
| Area | Workflows |
| Runs | api, ui |
| Run it | `make usecase-test UC=uc-400` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | Two branches meet at a Join and the step after it runs once; a skipped branch reads null; a plain meeting step is warned | api | 1-4 | 2 |
| S2 | A Wait goes on after its time or date, and a value that is not a date leaves by error; a review left waiting is reminded until decided | api | 5-9 | 8 |
| S3 | A Start workflow step opens one live child per item, in order and once; a test run's children are test runs | api | 10-14 | 11 |
| S4 | The same runs read from their console pages, and Priya decides the review in Human Tasks | ui | 1-13 | 2 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the workflows | Builder | the `builder` profile |
| Maya Okafor, who decides the review | Approver | the `approver` profile |
| Priya Shah, who decides it in the console | Team admin | the console login |

## Before you start

The api layer signs in on the stack `make up` started and makes its own workflows (names carry a random tag), which it archives at the end. The ui layer starts its own stack on the scripted model with platform sign-in. The worker runs every workflow; the reminder interval is set to about two seconds. No model is called.

## Steps

### 1. Read the checks

The numbered checks in api.py and ui.mjs carry the steps, in order, with the words each prints. The ui checks repeat the api ones as a person sees them: the run page's steps and outcome, the reminders listed in Activity, and the children listed on the intake's run page.

## What proves it

> [!IMPORTANT]
> Check 2 fails when the step after a Join runs more than once or without both branches' outputs; check 8 fails when a waiting review is not reminded; check 11 fails when the children are not one per item.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no model is called |
| Replaces | uc-403 and uc-209, and the old uc-400 page and scripts |
