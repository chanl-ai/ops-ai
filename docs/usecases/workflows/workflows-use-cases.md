# Workflows use cases

Status: current (draft). Every use case about writing, checking, publishing and running a workflow, its schedules and
its replays, with the jobs written so far, where each old id went, and what is left. Workflows that only carry a task,
a case, a mailbox, a document or a tool policy belong to those areas' lists and are named in the last table.

One boundary rule sorts every id: a use case is in this area when its subject is the workflow itself (its draft, its
check, its publish, its run, its schedule, what a run says). It is in another area when the workflow only carries the
thing under test. Each page is written as the agents area's pages are: a story, numbered steps in Python, TypeScript
and the command line, an `api.py` and a `ui.mjs` beside it, a named step that fails when the job breaks.

## The jobs

Moved as they were into job folders (ui and api scripts unchanged apart from the target): uc-121 [full-page canvas](see-a-workflow-on-a-full-page-canvas/page.md), uc-122 [side sheet](edit-a-workflow-step-in-a-side-sheet/page.md), uc-486 [layout](see-workflow-steps-laid-out-cleanly/page.md), uc-252 [archive and restore](archive-and-restore-a-workflow/page.md).

| Id | Job | What it proves | Layers | Old ids it replaced |
|---|---|---|---|---|
| uc-008 | [Start a run and approve its wait](start-a-run-and-approve-its-wait/page.md) | A run over the limit waits for a person, a small one finishes at once, the approver's decision finishes the first, a viewer's is refused | api, sdk, cli, ui | the old uc-008 script |
| uc-092 | [Build a workflow and publish it](build-a-workflow-and-publish-it/page.md) | The check names a wiring mistake, a draft refuses a live run, the published version's run ends with its output, pause and resume, a second person's review in the console | api, sdk, cli, ui | the old uc-092 sdk and ui scripts |
| uc-623 | [Test-run a workflow and read why it failed](test-run-a-workflow-and-read-why-it-failed/page.md) | A test run succeeds, a request without its email is refused by the field, a failed run says its kind, code, step and a sentence for an end user | api, sdk, cli, ui | uc-workflows-2, the old uc-623 page and scripts |
| uc-workflows-1 | [Start a workflow on a schedule](start-a-workflow-on-a-schedule/page.md) | A rule is read in words, saved, refused under the floor and cleared; a scheduler's tick starts one run per key | api, sdk, cli, ui | the old uc-workflows-1 page and four scripts |
| uc-445 | [Start a run from a form](start-a-run-from-a-form/page.md) | The form's titles and card-type choice come from the trigger schema; a run holds the choice by its value (the SSN masked) and an uploaded file by its bare id | sdk, cli, ui | the old uc-445 script |
| uc-567 | [A run always ends with a clear outcome](a-run-always-ends-with-a-clear-outcome/page.md) | A finished run says its outcome, a waiting run says so until Cancel, Retry is refused on a run that is not Stuck; the Stuck run and the set-aside email stay in the ui and old api scripts | sdk, cli, ui | the old uc-567 scripts (api still in agents-service/scripts) |
| uc-084 | [An agent finds and runs a workflow](an-agent-finds-and-runs-a-workflow/page.md) | A published workflow is offered to agents as a tool and a grant lands on the draft; the chat search and run are in the ui and old api scripts. The ui is red on an empty search (card: bugs-workflows) | sdk, cli, ui | the old uc-084 scripts (api still in agents-service/scripts) |
| uc-512 | [Read a workflow step in plain words](read-a-workflow-step-in-plain-words/page.md) | A step lists what it receives, with the last run's values and the email masked, and a field is picked by name | api, sdk, ui | the old uc-512 page and three scripts |

## Checks that moved to a service test

| Old check | Now proved by |
|---|---|
| uc-workflows-1: the worker's schedule clock starts one run at each slot and one catch-up after an outage (checks 9, 10) | `services/agents-service/tests/engine/test_schedule_clock.py` |
| uc-workflows-1: a daily rule runs once on the days the clocks change, and a rule with a field its kind lacks is refused (checks 13, 14) | `packages/ops_store/tests/test_schedule_kinds.py` |
| uc-512: a member without the workflows view cell is refused the sample (403) | `services/agents-service/tests/api/test_engine_sample.py:94` |
| uc-092 ui, old check 3: the agent field lists the published agents from the option source | The list's source is `services/agents-service/tests/engine/test_lifecycle.py::test_only_live_workflows_are_offered_as_options`. The console's drawing of it is not covered: the click on the palette's Agent item was not stable in 3 of 4 runs on a loaded Mac, so the check was dropped and the instability is reported as a product observation |
| uc-092: a queued run is cancelled and no worker runs a step of it | stays in `build-a-workflow-and-publish-it/ui.mjs` check 10 |

## Ids this lane did not touch

| Ids | Where they belong | Why they stay |
|---|---|---|
| uc-003, uc-004, uc-005, uc-019 | the thread and graph API (v1), for pm | Checked against `services/agents-service/openapi.json`: `/v1/threads`, `/v1/threads/{id}/runs`, `/reviews/{id}/decision`, `/v1/graphs`, `/v1/graphs/{name}/versions`, `/v1/workflows/{id}/draft`, `/test`, `/validate`, `/publish-requests` and `/v1/publish-requests/{id}/decision` all still exist, so these are not a retired feature and stay. uc-006 was deleted: timer-fire route removed (`/v1/threads/{id}/timers/{timer}/fire` is not in the document). pm decided to keep the others |
| uc-761 | next job: edit a workflow that saves itself and compare its versions | sdk, cli and ui scripts still in the console folder |
| uc-400, uc-403, uc-209, uc-525, uc-081, uc-401, uc-262 | next job: join, wait and fan out in a workflow | Step behaviour a run shows; their api and ui scripts move into one job |
| uc-233, uc-228, uc-466, uc-756 | start-a-run-from-a-form (uc-445) when folded in | Other start-form scripts, still in their service folders; not folded or deleted yet |
| uc-763, uc-115, uc-123, uc-141, uc-508, uc-477 | a-run-always-ends-with-a-clear-outcome (uc-567) when folded in | Run outcomes, Stuck and Retry, the run's canvas and activity |
| uc-124, uc-568, uc-620 | next job: a workflow reads a document (uc-084 is its own job now) | Agent and document steps |
| uc-225, uc-782, uc-053, uc-143, uc-139, uc-251, uc-500 | Human tasks and cases | The workflow only carries the task or case |
| uc-150, uc-192, uc-199, uc-210, uc-223, uc-226 | Files and documents (mailboxes) | The workflow only carries the email |
| uc-041, uc-230, uc-266, uc-397, uc-617, uc-695, uc-700, uc-707, uc-709, uc-721, uc-755, uc-396 | Tools and apps | The workflow only carries the tool call or the account |
| uc-020, uc-087, uc-469, uc-743 | Chat | The run is started from chat |
| uc-130, uc-133, uc-265, uc-590, uc-563 | Agents and Start | An agent's channels, an agent's test reply, masking, a plugin pack, the sample team |
