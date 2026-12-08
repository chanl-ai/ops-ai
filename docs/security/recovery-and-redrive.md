# Recovery and redrive

Status: current.

A process can stop in the middle of a customer's request, for example when a server restarts. A risk reviewer wants to know whether the model is asked twice, whether a payment or a record change is sent twice, and who may start the run again. Ops AI saves a workflow run and a chat reply in the database step by step. A replacement process picks up from the last saved step, and a write to your systems goes out a second time only when the record proves the first one did nothing.

This page shows you how to restart a failed run safely, and what Ops AI does without being asked. The console button is called **Retry** on both a Failed and a Stuck run. In the API, the SDKs and the command line, sending a Failed or Stuck run on from the step that failed is a redrive, and continuing a Stuck run from its last saved step is a retry.

## Retry a failed run

A builder fixes the cause of a failure and then sends the run on from where it stopped.

<!-- site: steps -->
1. Open the failed run in **Agent Builder › Workflows › Runs**. The page names the step that failed, the attempt, the kind of error and whether trying again could help.
2. Fix the cause, for example by setting the address on the app connection the step uses.
3. Press **Retry**. The run goes back to Queued, runs the failed step again as its next attempt and carries on, on the version it started on.
4. If the workflow has a newer live version, **Retry** opens a menu instead. **Use v{N}** goes on with the version the run started on, where {N} is that version's number. **Use live** goes on with the live version, so a run that failed on a mistake you have since fixed runs on the fix. Only the steps the live version changed, and every step after one, run again. A write among them is checked against the gateway's record before it is sent again.
5. Look at the steps that finished before the failure. Each of them shows a single attempt. Ops AI reused the result it had saved for those steps and did not run them again.

Without the console, send `POST /v1/runs/{id}/redrive` with `{"version": "pinned"}` or `{"version": "live"}`. A call with no body stays on the version the run started on. From TypeScript, `ops.runs.redrive(runId)` does the same on the version the run started on. For bulk work, run `opsai runs bulk redrive` with a filter.

## What a retry looks like

The run ends as Succeeded. The steps that had already finished show one attempt each, the failed step shows its earlier attempt marked as redriven, and nothing was sent to your systems twice. A run that cannot continue on its own ends as Failed with one error record that names the step, the attempt, the kind of error and whether a retry can help.

## Rerunning by hand

Without saved steps, the usual answer to a crash is to start the whole run again. For a run that already approved a credit and sent it, starting over means either asking the approver again or sending the credit a second time. Ops AI avoids both by keeping each step's result and by checking the gateway's record before it sends a write again.

## How a run moves

<!-- site: state caption="The states a workflow run passes through, and what moves a failed or stuck run on" -->
- **Queued**: Waiting for a worker
  - **Running**: A worker claims the run
- **Running**: A worker is on a step
  - **Succeeded**: The last step finishes
  - **Failed**: A step fails and a retry cannot help
  - **Stuck**: The run stopped and needs a person, for example after a write whose outcome is unclear
- **Stuck**: Waiting for a person
  - **Queued**: Retry continues from the last saved step, or a redrive runs again from the failed step
- **Failed**: Ended with one error record
  - **Queued**: Retry runs the failed step again, on the version the run started on or on the live one
- **Succeeded**: Finished

## What happens when something dies

| Situation | What happens | What is never repeated |
|---|---|---|
| A worker dies in the middle of a step | Its claim on the run lapses. Another worker takes the run over at the last saved step, and the first worker can write nothing more | A finished step, a recorded model answer, a write the gateway has a record of |
| The API process dies in the middle of a chat reply | The reply is saved as work of its own. A worker takes it over and continues the thread from its last checkpoint under the same turn | A tool call already made in that turn |
| The outcome of a write is unknown, for example after a timeout | The gateway's record decides. If the record shows it was done, the step takes that answer. If it shows the call never arrived, the write is sent once more under a new key. Otherwise the run stops as Stuck for a person | The write itself, unless the gateway proves it never ran |
| An event between two services cannot be delivered | The sending side retries with a wait of up to a minute. After 15 failures, about ten minutes, the event is a dead letter. It is kept with its last error and never sent again on its own | The change the event reports, which was saved together with the event |

Each step has its own number of attempts: three for reads and writes, two for model calls and one for a step that waits for a person. A step stops retrying after 15 minutes, and only an error that a second try could pass is tried again.

## Retry and redrive

| Command | Applies to | What it does |
|---|---|---|
| Retry | A Stuck run | Continues from its last saved step and repeats no recorded step |
| Redrive | A Failed or Stuck run | Runs again from the failed step, on the version the run started on. A publish made after the run started is not used unless you choose the live version. No earlier step is repeated |
| Redrive on the live version | A Failed or Stuck run | Moves the run onto the workflow's live version, then runs again from the failed step. The steps the live version changed, and every step after one, run again. A write among them is checked against the gateway's record first |
| Redrive of a failed write | A failed write step | Sends the write again, on its earlier approval and with the arguments that were approved, only when the answer proves it did nothing: it was refused, it was never sent, the gateway refused it before sending, or your system refused it with a 4xx error. After a timeout, a 5xx error, a call that broke off or an answer that could not be read, the gateway's record decides, and an unclear record stops the run for a person |

Only the failed step runs again, unless you choose the live version and it changed earlier steps. The failed attempt stays on the run as history, marked redriven.

A redrive is refused with a 409 when it cannot go on.

| Code | When |
|---|---|
| `run_not_redrivable` | The run is neither Failed nor Stuck |
| `not_live` | You chose the live version and the workflow has none |
| `step_not_in_version` | You chose the live version and it no longer has the step that failed, or the step a Stuck run waits at |

## Who may do it

| Action | Who may do it |
|---|---|
| Retry or redrive one run | Whoever may cancel it: the person who started it, or an admin or reviewer of its team. An API key may act only on runs started under its own identity |
| Redrive or cancel many runs at once | Anyone who may cancel those runs. Use `opsai runs bulk redrive` with a filter on workflow, error kind, error code or start time. A call acts on at most 500 runs of your own team, and lists the runs it skipped |

Delivered events are kept for a week and pruned hourly. A dead letter is kept until it is sent again.

## What you cannot do yet

- Dead letters have no route or screen. Nothing lists them, and sending one again needs an operator with access to the service's database.
- Bulk redrive and cancel have no console screen.
- The Python SDK's `ops.runs.redrive(run_id)` and `opsai runs redrive <run-id>` fail with a `TypeError`, because the call does not send the version the API now asks for. Use the console, the TypeScript SDK or the HTTP API. From Python, `ops.raw.agents.runs_redrive_engine(run_id, {"version": "pinned"})` works.
- Moving a Stuck run onto the live version is possible only through the API. The console menu is offered on a Failed run, and no SDK method or command line option chooses the live version.
- No tool yet declares how its writes may be settled after the gateway died, so every such write stops the run as Stuck for a person. No tool passes the run and step key on to the system it writes to.
- Redriving a run whose Run workflow step failed because a child run failed finds the same child and fails again. Redrive the child run instead.
- Redrive is offered on any Failed run, of any age, including one that ended at an End step the builder marked as a failure.
- These guarantees are proved by tests on PostgreSQL and by a kill test on one machine. A kill test on a deployed preview has not been run.

## Next

<!-- site: cards -->
- **[Access, approvals and audit](access-approvals-and-audit.md)**: Which writes wait for a person, and what is recorded.
- **[Model calls](model-calls.md)**: The gateway every model call goes through, with its log.
- **[Workflows](../guide/workflows.md)**: Retry, redrive and the other run commands.
