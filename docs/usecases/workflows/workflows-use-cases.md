# Workflows use cases

Status: current (draft). Every use case about writing, checking, publishing and running a workflow, its schedules and
its replays, with the jobs written so far, where each old id went, and what is left. Workflows that only carry a task,
a case, a mailbox, a document or a tool policy belong to those areas' lists and are named in the last table.

One boundary rule sorts every id: a use case is in this area when its subject is the workflow itself (its draft, its
check, its publish, its run, its schedule, what a run says). It is in another area when the workflow only carries the
thing under test. Each page is written as the agents area's pages are: a story, numbered steps in Python, TypeScript
and the command line, an `api.py` and a `ui.mjs` beside it, a named step that fails when the job breaks.

## The jobs

Moved as they were into job folders (ui and api scripts unchanged apart from the target): uc-121 [full-page canvas](see-a-workflow-on-a-full-page-canvas/page.md), uc-122 [side sheet](edit-a-workflow-step-in-a-side-sheet/page.md), uc-486 [layout](see-workflow-steps-laid-out-cleanly/page.md), uc-252 [archive and restore](archive-and-restore-a-workflow/page.md). uc-568, uc-761, uc-756, uc-262 and uc-115 have Python, TypeScript or CLI tabs in their pages beside their ui scripts (see the table); the api scripts of uc-568, uc-756 and uc-262 stay in agents-service/scripts.

| Id | Job | What it proves | Layers | Old ids it replaced |
|---|---|---|---|---|
| uc-008 | [Start a run and approve its wait](start-a-run-and-approve-its-wait/page.md) | A run over the limit waits for a person, a small one finishes at once, the approver's decision finishes the first, a viewer's is refused | api, sdk, cli, ui | the old uc-008 script |
| uc-092 | [Build a workflow and publish it](build-a-workflow-and-publish-it/page.md) | The check names a wiring mistake, a draft refuses a live run, the published version's run ends with its output, pause and resume, a second person's review in the console | api, sdk, cli, ui | the old uc-092 sdk and ui scripts |
| uc-623 | [Test-run a workflow and read why it failed](test-run-a-workflow-and-read-why-it-failed/page.md) | A test run succeeds, a request without its email is refused by the field, a failed run says its kind, code, step and a sentence for an end user | api, sdk, cli, ui | uc-workflows-2, the old uc-623 page and scripts |
| uc-workflows-1 | [Start a workflow on a schedule](start-a-workflow-on-a-schedule/page.md) | A rule is read in words, saved, refused under the floor and cleared; a scheduler's tick starts one run per key | api, sdk, cli, ui | the old uc-workflows-1 page and four scripts |
| uc-445 | [Start a run from a form](start-a-run-from-a-form/page.md) | The form's titles and card-type choice come from the trigger schema; a run holds the choice by its value (the SSN masked) and an uploaded file by its bare id, and its page links the file by name | sdk, cli, ui | the old uc-445 script |
| uc-567 | [A run always ends with a clear outcome](a-run-always-ends-with-a-clear-outcome/page.md) | A finished run says its outcome, a waiting run says so until Cancel, Retry is refused on a run that is not Stuck, and Activity lists the retried run with how it ended; the Stuck run and the set-aside email stay in the ui and old api scripts | sdk, cli, ui | the old uc-567 scripts (api still in agents-service/scripts) |
| uc-084 | [An agent finds and runs a workflow](an-agent-finds-and-runs-a-workflow/page.md) | A published workflow is offered to agents as a tool and a grant lands on the draft; the chat search and run are in the ui and old api scripts. The ui is red on an empty search (card: bugs-workflows) | sdk, cli, ui | the old uc-084 scripts (api still in agents-service/scripts) |
| uc-512 | [Read a workflow step in plain words](read-a-workflow-step-in-plain-words/page.md) | A step lists what it receives, with the last run's values and the email masked, and a field is picked by name | api, sdk, ui | the old uc-512 page and three scripts |
| uc-761 | [Edit a workflow that saves itself and compare its versions](edit-a-workflow-that-saves-itself/page.md) | A change saves itself and makes no version, a save on an older copy is refused as stale, the diff names the changed step and one call publishes the copy. The CLI cannot send an older base (card: bugs-workflows) | sdk, cli, ui | the old uc-761 ui script and the sdk and cli scripts in console/scripts |
| uc-262 | [Run AI steps in a workflow](run-ai-steps-in-a-workflow/page.md) | An admin turns AI steps on, the dispute mail run ends Disputed, and each step's output keeps the amount, the fields and a reply about the dispute | sdk, cli, ui | the old uc-262 ui script (api still in agents-service/scripts) |
| uc-568 | [Read a document in a workflow](read-a-document-in-a-workflow/page.md) | A CSV runs once per row with a dry run first and the failed row counted. Steps 4 to 7 run the builder skill's script in the CLI tab (dry run, create, test run to Human review, refused create on a non-local profile) and the SDK can do the middle two; reading a document and the form stay in the ui and api scripts; the CLI has no verb for them (card: bugs-workflows) | sdk, cli, ui | the old uc-568 ui script and cli script (api still in agents-service/scripts) |
| uc-756 | [Fill in a shared form signed out](fill-in-a-shared-form-signed-out/page.md) | A signed-out client opens the shared link, a wrong token is refused, the submission starts a run stamped as the form's, and an approval finishes it held. No CLI tab: `opsai workflows form` is planned (card: bugs-workflows) | sdk, ui | the old uc-756 ui script (api still in agents-service/scripts) |
| uc-115 | [Read a run on its canvas](read-a-run-on-its-canvas/page.md) | A run's steps are marked passed, failed or skipped, the failed step opens with its input and error, an unplaced workflow is laid out, and a workflow that will not load shows Retry; the SDK and CLI read the same from a run's steps | sdk, cli, ui | the old uc-115 page and ui script (moved from console) |

## Checks that moved to a service test

| Old check | Now proved by |
|---|---|
| uc-workflows-1: the worker's schedule clock starts one run at each slot and one catch-up after an outage (checks 9, 10) | `services/agents-service/tests/engine/test_schedule_clock.py` |
| uc-workflows-1: a daily rule runs once on the days the clocks change, and a rule with a field its kind lacks is refused (checks 13, 14) | `packages/ops_store/tests/test_schedule_kinds.py` |
| uc-512: a member without the workflows view cell is refused the sample (403) | `services/agents-service/tests/api/test_engine_sample.py:94` |
| uc-092 ui, old check 3: the agent field lists the published agents from the option source | The list's source is `services/agents-service/tests/engine/test_lifecycle.py::test_only_live_workflows_are_offered_as_options`. The console's drawing of it is not covered: the click on the palette's Agent item was not stable in 3 of 4 runs on a loaded Mac, so the check was dropped and the instability is reported as a product observation |
| uc-092: a queued run is cancelled and no worker runs a step of it | stays in `build-a-workflow-and-publish-it/ui.mjs` check 10 |

## Where the old ids went

Decided 2026-11-30. A deleted id's reason is one of: a job that is gone, or one that two use cases prove.

| Old id | Fate |
|---|---|
| uc-233 | folded into uc-445 as ui check 2c (the run page links the uploaded file by its name); its form labels, upload, picker and file id are uc-445 checks 1b, 2a, 2b and 3. Deleted |
| uc-228 | deleted: opening a run from the list is uc-445 check 1a, the run page is read by uc-567 ui checks 3 to 6, and the case page by uc-251 in Human tasks and cases; the screenshot set was a refactor comparison, which the walks do |
| uc-466 | deleted: Files start and a re-upload reusing the file are uc-445 steps 2 and 3, the email run is uc-477, and a sub-workflow not offered is `services/agents-service/tests/api/test_workflow_start_kind.py` |
| uc-756 | new job: [fill in a shared form signed out](fill-in-a-shared-form-signed-out/page.md); Python and TypeScript tabs added, the api script stays |
| uc-141 | check 1 (Activity lists the run by its workflow, kind and outcome) is uc-567 ui check 6c. The Kind filter, source link and row open belong to Team admin (the Activity page); the script stays in `console/scripts` for that list |
| uc-763 | deleted: a killed worker, the takeover and the redrive from the failed step are `services/agents-service/tests/engine/test_redrive.py`, `tests/engine/test_run_reconciler.py` and `tests/api/test_run_redrive.py`; the Stuck run and Retry in the console are uc-567 |
| uc-115, uc-123, uc-508, uc-477 | not folded into uc-567: a run's graph states (115), role-hidden controls (123, People and access), steps in sentences (508, Human tasks and cases) and an email-started run's page (477, Files and documents) add no step to uc-567. 115 is now its own job, [read a run on its canvas](read-a-run-on-its-canvas/page.md) |
| uc-525 | deleted: park and resume on a long read, a signed callback resuming once, a forged token refused and the time limit taking its own port are `tests/engine/test_external_wait.py` and `tests/engine/test_engine_waits.py`; Wait for a time or date is uc-400 |
| uc-081 | deleted: a redrive reruns no finished step and sends no write twice is `tests/engine/test_redrive.py` and `tests/engine/test_journal_fence.py`; a run through the queue is uc-008 and uc-092 |
| uc-401 | deleted: each step's output shape by port and a misspelt mapping warned are `packages/ops_engine/tests/test_output_shapes.py` |
| uc-124, uc-620 | deleted: an uploaded document read as fields and a file that ends read or with a reason are uc-568's job, and `tests/engine/test_system_extract.py` and `tests/engine/test_seeded_file_runs.py` |
| uc-568 cli script (`agents-service/scripts/test-uc-568-cli.py`, steps 21-24) | deleted: moved into the page's CLI steps ([read a document in a workflow](read-a-document-in-a-workflow/page.md) steps 4 to 7) |
| uc-568 | new job: [read a document in a workflow](read-a-document-in-a-workflow/page.md); batch tabs added in Python, TypeScript and CLI, the api script stays |
| uc-262 | new job: [run AI steps in a workflow](run-ai-steps-in-a-workflow/page.md); tabs added in Python, TypeScript and CLI, the api script stays |
| uc-761 | new job: [edit a workflow that saves itself and compare its versions](edit-a-workflow-that-saves-itself/page.md); its sdk and cli scripts are folded into the page's tabs and deleted from console/scripts |

## Ids this lane did not touch

| Ids | Where they belong | Why they stay |
|---|---|---|
| uc-003, uc-004, uc-005, uc-019 | the thread and graph API (v1), for pm | Checked against `services/agents-service/openapi.json`: `/v1/threads`, `/v1/threads/{id}/runs`, `/reviews/{id}/decision`, `/v1/graphs`, `/v1/graphs/{name}/versions`, `/v1/workflows/{id}/draft`, `/test`, `/validate`, `/publish-requests` and `/v1/publish-requests/{id}/decision` all still exist, so these are not a retired feature and stay. uc-006 was deleted: timer-fire route removed (`/v1/threads/{id}/timers/{timer}/fire` is not in the document). pm decided to keep the others |
| uc-225, uc-782, uc-053, uc-143, uc-139, uc-251, uc-500 | Human tasks and cases | The workflow only carries the task or case |
| uc-150, uc-192, uc-199, uc-210, uc-223, uc-226 | Files and documents (mailboxes) | The workflow only carries the email |
| uc-041, uc-230, uc-266, uc-397, uc-617, uc-695, uc-700, uc-707, uc-709, uc-721, uc-755, uc-396 | Tools and apps | The workflow only carries the tool call or the account |
| uc-020, uc-087, uc-469, uc-743 | Chat | The run is started from chat |
| uc-130, uc-133, uc-265, uc-590, uc-563 | Agents and Start | An agent's channels, an agent's test reply, masking, a plugin pack, the sample team |
