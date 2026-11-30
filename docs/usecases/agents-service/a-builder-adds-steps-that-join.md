# A builder adds steps that join the selected one and keys act only on the canvas

Status: current. Id: `uc-951`. Service: `agents-service`. Layers: ui.

Short title: A builder adds steps that join the selected one and keys act only on the canvas

## Story

As a builder, I want a step I add to join the one I selected, and canvas keys to act only on the canvas, so that I do not
drag every wire by hand or add steps while typing elsewhere.

## People

| Person | Role | Does what |
|---|---|---|
| James Richardson | builder | adds a review to an invoice check |

## In this example

In this example James opens an invoice check whose If has only its true way wired, selects the If and adds a Human
review. It assumes the demo stack.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A step added with a step selected arrives wired from that step's first free way | ui | 1 | 1 |
| S2 | A canvas key pressed with focus outside the canvas does nothing | ui | 2 | 2 |

## Preconditions

| Needs | How |
|---|---|
| PostgreSQL and OPA | `make db-up` |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Select the If, close its sheet, press N and pick Human review | A wire runs from the If's false way into the review |
| 2 | Focus the Run button and press N | The step list does not open |

Leaving with a change autosave has not stored asks first through the page's leave guard; starting a run stores the
waiting change before the page moves to the run.

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `agents-service/scripts/test-uc-951-ui.mjs` | written |

## Non-vacuous check

Step 1 fails with `attachAfter` reverted to adding the step alone (no wire); step 2 fails with the canvas-focus check
removed from the key handler (the list opens).
