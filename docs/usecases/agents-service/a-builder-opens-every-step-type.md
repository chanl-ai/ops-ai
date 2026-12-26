# A builder opens every step type and reads only plain words

Status: current. Id: `uc-1016`. Service: `agents-service`. Layers: ui.

Short title: A builder opens every step type and reads only plain words

## Story

As a builder, I want every kind of workflow step to say in plain words what it does and what is wrong with it, so that I
can set up a step I have never used without knowing its code names.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | Opens one step of every installed type, opens every list and presses every Fix |

## In this example

In this example we will open a workflow that holds one step of every installed type, some with a setting typed wrong. It
assumes the tools the demo workspace offers, so a Call a tool step has actions to list. The states of one step's sheet
and picking a value from an earlier step are `uc-512` (`step-sheet-plain-words.md`); the steps here keep the numbers
they had there.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder opens every step type with every list open and reads only plain words, and each Fix goes to its setting | ui | 20 | 20 |
| S2 | A builder reads what a step waits for and is offered only choices that fit | ui | 21, 22 | 21 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |
| Tools to call | The script starts tools-service with its gateway |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 20 | Open one step of every installed type, open every list and the field picker on each, and press every Fix | No type id, `$.` path, port, schema or operator code word anywhere; no problem names a step by its id; no Fix lands on Name |
| 21 | Open Human review's Approves, Call a tool's Approved by and an If condition's operator list | Approves lists only the tool step by its name, Approved by only the review, and the operators read in words (Equal to, At least) |
| 22 | Open Human review and Classify | The review says it waits for a person, not that it gives up after seconds; Classify categories have no Authorises choice |

Under step 20 the script also checks that a problem about a setting offers Fix and Fix reaches that setting (20b), and
that a mistyped category, rule field, field key or choice reads as one problem naming the step and the setting (20c).

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `agents-service/scripts/test-uc-1016-ui.mjs` | passes |

## Non-vacuous check

Step 20 counts a list that does not open or comes back empty as a failure, so a scan that opened nothing cannot pass.
Four steps carry a mistyped setting on purpose: 20c needs their problems to be listed, so a sheet that hides problems
fails it.
