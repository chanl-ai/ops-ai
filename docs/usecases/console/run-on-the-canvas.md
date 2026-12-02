# A run shows its workflow graph read-only with what passed, failed and was skipped

Status: current. Id: `uc-115`. Service: `console`. Layers: ui.

A run opens on the workflow's own canvas, read-only, each step marked passed, failed or
skipped, with its input and output one click away, so a failure is found in seconds instead of in the step table.

## Preconditions

| Needs | How |
|---|---|
| The ui stack and one workflow worker | the ui harness with a workflow runner worker locally, or the deployed worker on staging; signed in as James locally, or the builder role account on staging with every name prefixed and cleaned up. The script saves its own three workflows; none calls a model |

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | Save a summary workflow, run it for Priya Natarajan and open the run | Request, Summarise the customer and Summarised passed; No summary skipped |
| 2 | Save a workflow whose formula step reads a balance off a customer that is only a name, run it for Nobody Known and open the run | Summarise the customer failed; No summary passed; Summarised skipped |
| 3 | Click the failed step | The step sheet shows its input (the customer) and its error |
| 4 | Save a three-step workflow with no node positions, run it and open the run | The canvas lays it out as the editor does: no two nodes on one spot |
| 5 | Open that run while the workflow cannot be read (the request answers 500) | The Graph section shows an error with Retry; while it loads it shows a placeholder |

## Acceptance layers

| Layer | Script | State |
|---|---|---|
| ui | `console/scripts/test-uc-115-ui.mjs` | passing |
