# The workflow editor saves only what a person changed and undoes it step by step

Status: current. Id: `uc-1404`. Service: `console`. Layers: ui.

The workflow editor saves by itself, and only when there is something to save: when a field is left, or 3 seconds after
the last change. A click that slips, a change put back and typing with pauses send nothing, and each undo is stored as a
change of its own, so the canvas a person sees is the copy that opens next time.

## Preconditions

| Needs | How |
|---|---|
| A builder and one workflow of three steps (Limit asked, Note the new limit, Done) that is never published | the ui harness on its own stack, or the deployed app; signed in as James locally, or the builder role account on staging with every name prefixed and cleaned up |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James changes a step's name, puts it back and leaves the field | Nothing is saved |
| 2 | He changes the name and leaves the field | One save goes at once, before the 3 second wait |
| 3 | He types with short pauses | Nothing is saved until he leaves the field |
| 4 | He presses a step and slips 2 px | The step opens and nothing is saved |
| 5 | He presses Tidy up, then Undo, and opens the workflow again | The layout from before Tidy up is stored and drawn |
| 6 | He deletes a step, then undoes once and opens the workflow again | The step and its connection are back, stored and drawn |
| 7 | He drags a step 12 px | The step moves, one save goes, and its panel stays shut |
| 8 | He drags a step 4 px, then 6 px | The step moves by as much as the pointer did, with one save each |
| 9 | He moves a step, connects two steps and adds one, and undoes each | Each undo is stored; opened again, the canvas holds the three steps |
| 10 | He moves a step, types in another step's name and undoes there | The typing goes back and the moved step stays where it is |
| 11 | On a 390 px touch screen he drags a step | The step moves and the move is stored |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-1404-ui.mjs` | passing |

## Non-vacuous check

Step 1 fails when the editor sends a draft equal to the stored copy, and step 2 is its pair: a real change is sent at
once. Step 8 fails when a drag loses the first pixels before it is taken for a drag.
