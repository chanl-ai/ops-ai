# A paused agent stops the publish of a workflow that runs it

Status: current. Id: `uc-1405`. Service: `console`. Layers: ui.

A workflow whose step runs a paused agent cannot go live. Publish names the agent and the step that uses it and links to
the agent's page, since the fix is a resume there and not a change to the workflow; once the agent runs again, Publish
lists nothing.

## Preconditions

| Needs | How |
|---|---|
| A builder, and a team whose publishes go live without a review | the ui harness on its own stack, or the deployed app; signed in as James locally, or the builder role account on staging with every name prefixed and cleaned up |
| AI steps on for the team | the script turns them on when they are off, as the builder may, and puts back what the team had. Nothing else runs beside it: the change ends every session signed in before it |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | James pauses the Payee checker agent that the live New payee check workflow's Check payee step runs, breaks the Note the new limit step and opens Publish | A row reads "Payee checker is paused. Resume it to publish." with "Used by step Check payee" and an Open agent link to the agent's page, and no Fix; the broken step's row has Fix; Publish cannot be pressed |
| 2 | He fixes the step, presses Resume agent on the agent's page and opens Publish again | The agent runs again and Publish lists no problem |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-1405-ui.mjs` | passing |

## Non-vacuous check

Step 1 fails when the publish check skips paused agents: the row and its link are missing. Step 2 is its pair, so the
row does not stay for a reason of its own.
