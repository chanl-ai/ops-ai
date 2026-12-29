# The skill editor saves a field when it is left and a change after an idle moment

Status: current. Id: `uc-1406`. Service: `console`. Layers: ui.

A builder edits a skill without pressing Save: the page saves a field when it is left and, when nobody leaves it, 3
seconds after the last change, with nothing sent in between.

## Preconditions

| Needs | How |
|---|---|
| A builder and one skill that is never published | the ui harness on its own stack, or the deployed app; signed in as James locally, or the builder role account on staging with every name prefixed and cleaned up |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James types at the end of Use when and leaves the field | The change is saved at once and is stored |
| 2 | He types in Use when again and waits in the field | Nothing goes in the first second; the change is saved after 3 seconds, and both changes are stored |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-1406-ui.mjs` | passing |

## Non-vacuous check

Step 2 fails when every key press is saved, and when a change waits for the field to be left.
