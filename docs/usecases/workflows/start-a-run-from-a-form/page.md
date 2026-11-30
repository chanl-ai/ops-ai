# Start a run from a form

Status: draft. In this example, a person on the operations desk starts a card dispute workflow and a levy notice workflow from the Workflows list. Choosing one opens its form, the labels come from the schema's titles, the card type is a choice and the notice's file is uploaded or picked from Files, and the run receives the choice by its value and the file by its id. It assumes a signed-in builder and the demo's card dispute and levy notice workflows.

| Use case | |
|---|---|
| Id | `uc-445` |
| Area | Workflows |
| Runs | ui |
| Run it | `make usecase-test UC=uc-445` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A person chooses a workflow and its form opens with titled labels, a choice for the card type and an upload or picker for the file | ui | 1-3 | 1d, 2b, 3 |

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
> Check 1d fails when the run does not receive the card type by its value; check 2b fails when an uploaded file does not reach the run as its bare id.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no real model is called |
| Replaces | the old uc-445 script (moved as it was). uc-233, uc-228, uc-466 and uc-756 are other start-from-a-form scripts still in their service folders. |
