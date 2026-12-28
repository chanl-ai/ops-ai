# Recovery and redrive

Status: current.

A process can stop partway through a customer's request, for example when a server restarts. A risk reviewer will want to know whether the model is asked twice, whether a payment or record change is sent twice, and who may start the run again. Ops AI saves each workflow run and chat reply to the database one step at a time. A replacement process continues from the last saved step. A change to one of your systems is sent again only when the record shows the first attempt had no effect.

This page shows you how to restart a failed run safely, and what Ops AI does on its own. In the console, **Retry** on a Failed run is a redrive, and **Retry** on a Stuck run is a retry. The API, the SDKs and the command line use those two names. A redrive runs a Failed or Stuck run again from the step that failed. A retry continues a Stuck run from its last saved step.

## Retry a failed run

A builder fixes the cause of a failure and then sends the run on from where it stopped.

<!-- site: steps -->
1. Open the failed run in **Agent Builder › Workflows › Runs**. The page names the step that failed, the attempt, the kind of error and whether trying again could help.
2. Fix the cause, for example by setting the address on the app connection the step uses.
3. Press **Retry**. The run goes back to Queued, runs the failed step again as its next attempt and carries on, on the version it started on.
4. If the workflow has a newer live version, **Retry** opens a menu instead. **Use v{N}** continues on the version the run started on, where {N} is that version's number. **Use live** moves the run to the live version, so a run that failed on a mistake you have since fixed now runs with the fix. Ops AI runs again the steps the live version changed and every step after the first of them. Before it resends a change to one of your systems among those steps, it checks the Data Gateway's record of that change.
5. Look at the steps that finished before the failure. Each of them shows a single attempt. Ops AI reused the result it had saved for those steps and did not run them again.

Without the console, send `POST /v1/runs/{id}/redrive` with `{"version": "pinned"}` or `{"version": "live"}`. A call with no body stays on the version the run started on. From TypeScript, `ops.runs.redrive(runId)` does the same on the version the run started on. From Python, `ops.runs.redrive(run_id)` and `opsai runs redrive` fail today, and [What you cannot do yet](#what-you-cannot-do-yet) has the workaround. For bulk work, run `opsai runs bulk redrive` with a filter.

## What a redrive looks like

The run ends as Succeeded. The steps that had already finished show one attempt each, the failed step shows its earlier attempt marked as redriven, and nothing was sent to your systems twice. A run that cannot continue on its own ends as Failed with one error record that names the step, the attempt, the kind of error and whether a retry can help.

## Rerunning by hand

Without saved steps, the usual answer to a crash is to start the whole run again. For a run that already approved a credit and sent it, starting over means either asking the approver again or sending the credit a second time. Ops AI avoids both by keeping each step's result and by checking the Data Gateway's record before it sends a change again.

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

## When a process stops

| Situation | What happens | What is never repeated |
|---|---|---|
| A worker dies in the middle of a step | Its claim on the run lapses. Another worker takes the run over at the last saved step, and the first worker can write nothing more | A finished step, a recorded model answer, a write the Data Gateway has a record of |
| The API process dies in the middle of a chat reply | The reply is saved as work of its own. A worker takes it over and continues the thread from its last checkpoint under the same turn | A tool call already made in that turn |
| The outcome of a write is unknown, for example after a timeout | The Data Gateway's record decides. If the record shows it was done, the step takes that answer. If it shows the call never arrived, the write is sent once more under a new key. Otherwise the run stops as Stuck for a person | The write itself, unless the record proves it never ran |
| An event between two services cannot be delivered | The sending side retries with a wait of up to a minute. After 15 failures, about ten minutes, the event is a dead letter. It is kept with its last error until it is sent again, and is never sent again on its own. Delivered events are kept for a week and pruned hourly | The change the event reports, which was saved together with the event |

Ops AI tries reads and writes up to three times, model calls up to twice, and a step that waits for a person once. A step stops retrying after 15 minutes. Ops AI only tries again when the error is one that a second attempt could get past.

A model call is also sent again by the AI gateway when the provider is busy, up to two times inside each attempt, and only when the provider reports that it did not process the call. With the default settings one step can therefore send a model call up to six times. The gateway's own resends skip any call the provider may already have worked on, and a step's retry is a new attempt of that step ([Model calls](model-calls.md#a-busy-provider)).

## Retry and redrive

| Command | Applies to | What it does |
|---|---|---|
| Retry | A Stuck run | Continues from its last saved step and repeats no recorded step |
| Redrive | A Failed or Stuck run | Runs again from the failed step, on the version the run started on. A publish made after the run started is not used unless you choose the live version. No earlier step is repeated |
| Redrive on the live version | A Failed or Stuck run | Moves the run onto the workflow's live version. A Stuck run that waits at a step goes on waiting there. Any other run goes on from the failed step, and the steps the live version changed, with every step after the first of them, run again. A write among them is checked against the Data Gateway's record first. A run that would repeat a step it cannot do again is refused, as the table of codes below says |
| Redrive of a failed write | A failed write step | Sends the change again, under its earlier approval and with the approved arguments, only when the answer shows it had no effect. That covers a refused call, a call that was never sent, a call the Data Gateway refused before sending, and a 4xx error from your system other than 408. After a timeout, a 5xx error, a broken connection or an unreadable answer, the Data Gateway's record decides. If the record is unclear, the run stops and waits for a person |

Only the failed step runs again, unless you choose the live version and it changed earlier steps. The failed attempt stays on the run as history, marked redriven.

A redrive is refused with a 409 when it cannot go on.

| Code | When |
|---|---|
| `run_not_redrivable` | The run is neither Failed nor Stuck |
| `not_live` | You chose the live version and the workflow has none |
| `step_not_in_version` | You chose the live version and it no longer has the step that failed, or the step a Stuck run waits at |
| `steps_changed` | You chose the live version and it changed or removed a step that asked a person. For a Stuck run, this also covers an agent step that finished and, when the run waits, every step up to where it waits. A step counts as changed when a step before it changed, and as removed when its id changed. A new name alone changes nothing |

## Who may do it

| Action | Who may do it |
|---|---|
| Retry or redrive one run | Whoever may cancel it: the person who started it, or an admin or reviewer of its team. An API key may act only on runs started under its own identity |
| Redrive or cancel many runs at once | Anyone who may cancel those runs. Use `opsai runs bulk redrive` with a filter on workflow, error kind, error code or start time. A call acts on at most 500 runs of your own team, and lists the runs it skipped |

## What you cannot do yet

- Dead letters have no route or screen. Nothing lists them, and sending one again needs an operator with access to the service's database.
- Bulk redrive and cancel have no console screen.
- The Python SDK's `ops.runs.redrive(run_id)` and `opsai runs redrive <run-id>` fail with a `TypeError`, because the SDK method calls the generated `runs_redrive_engine` without the `body` argument it now requires. Use the console, the TypeScript SDK or the HTTP API. From Python, `ops.raw.agents.runs_redrive_engine(run_id, {"version": "pinned"})` works.
- Moving a Stuck run onto the live version is possible only through the API. The console menu is offered on a Failed run, and no SDK method or command line option chooses the live version.
- Tools cannot yet say how to confirm a change after the gateway stopped, so every such change stops the run as Stuck and waits for a person. Tools also do not yet pass the run and step key to the system they change.
- Redriving a run whose Run workflow step failed because a child run failed finds the same child and fails again. Redrive the child run instead.
- Redrive is offered on any Failed run, of any age, including one that ended at an End step the builder marked as a failure.
- Tests on PostgreSQL and a kill test on one machine confirm these guarantees. The kill test has not yet been run on a deployed preview.

## Next

<!-- site: cards -->
- **[Access, approvals and audit](access-approvals-and-audit.md)**: Which writes wait for a person, and what is recorded.
- **[Model calls](model-calls.md)**: The gateway every model call goes through, with its log.
- **[Workflows](../guide/workflows.md)**: Retry, redrive and the other run commands.
