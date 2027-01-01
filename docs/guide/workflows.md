# Workflows

Status: current.

If you open a case for each court order, place a hold only after a person approves it, and reply on the channel the request arrived on, a workflow runs those steps the same way every time. This page shows how to write one, publish it, start runs and schedule it.

A workflow is a versioned graph of typed steps. Each step's input and
output is saved as it runs, so a crash or a restart loses nothing and a write is never made twice. Some steps run an AI task,
such as an agent, a classification or an extraction. The other steps apply rules, call tools or wait for a person to decide. Rows marked
planned on this page are designed and not yet built.

## Route messages with an AI step

The [Quickstart](quickstart.md#run-your-first-workflow) writes a three-step workflow and runs it. This one adds an AI
step. It sorts a support message into billing or technical, and sends it out by `otherwise` when its confidence is below
0.6. Save it as `route.yaml`:

```yaml
schemaVersion: 2
id: route_support_message
name: Route an inbound support message
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Message,
   parameters: {inputSchema: {type: object, required: [text], properties: {text: {type: string}}}}}
- id: sort
  type: ops.ai.classify
  typeVersion: 1
  name: Classify
  parameters:
    text: $.input.text
    categories:
    - {name: billing, description: "invoices, charges, refunds"}
    - {name: technical, description: "login, outage, app"}
    minConfidence: 0.6
- {id: billing, type: ops.flow.end, typeVersion: 1, name: Billing, parameters: {outcome: billing}}
- {id: technical, type: ops.flow.end, typeVersion: 1, name: Technical, parameters: {outcome: technical}}
- {id: other, type: ops.flow.end, typeVersion: 1, name: Other, parameters: {outcome: other}}
- {id: failed, type: ops.flow.end, typeVersion: 1, name: Failed, parameters: {outcome: classify_failed, result: failed}}
connections:
- {from: {node: start, port: payload}, to: {node: sort, port: in}}
- {from: {node: sort, port: billing}, to: {node: billing, port: in}}
- {from: {node: sort, port: technical}, to: {node: technical, port: in}}
- {from: {node: sort, port: otherwise}, to: {node: other, port: in}}
- {from: {node: sort, port: error}, to: {node: failed, port: in}}
```

```bash
opsai workflows validate route.yaml
opsai workflows apply route.yaml
opsai workflows run route_support_message --wait --input '{"text": "I was charged twice this month."}'
```

```mermaid caption="Where each support message ends: a clear category goes to its own end, anything unsure goes to Other, and a model error ends as failed"
flowchart TD
  A[Message arrives] --> B[Classify]
  B -->|Billing| C[billing]
  B -->|Technical| D[technical]
  B -->|Below 0.6| E[other]
```

### When an AI step fails

An AI step or an agent step sends its run out by the `error` port, with no retry, when the model's reply cannot be used. Asking again would repeat the same call and its cost. The error says which of these happened:

| What happened | Error code |
|---|---|
| The reply does not fit the output schema | `schema_error` |
| The reply was cut off at the model's length limit | `reply_cut_off` |
| The provider's content filter stopped the reply | `reply_filtered` |
| The model sent nothing, or declined a step that asks for structured output | `reply_empty` |
| The model declined an agent step that asks for no structured output | `reply_declined` |

An agent step that asks for no structured output asks the model once more when it sends nothing, and fails if nothing comes again. Join a step to `error` that says what should happen then: no version of a workflow can be made while nothing follows it.

Each failed step records the model alias it asked for and the model that answered, so you can tell whether the alias fell back to another model. For `schema_error` the message also quotes the first 200 characters of the reply, which usually shows whether the model answered in prose or with the wrong fields. Where your team masks personal data in AI steps ([Data handling and masking](../security/data-handling-and-masking.md)), the quoted text is masked as well.

The sample message ends with the outcome `billing`. A model answer outside the categories leaves by `error` and ends as
`classify_failed`. `opsai workflows types` lists every step type by id, label and group, and
`opsai workflows type <id>` shows one type's ports and settings.

You do not need the console to build a workflow, but it shows and edits the same graph under **Agent Builder › Workflows**. [Open a workflow step and pick a field](edit-a-workflow-step.md) shows how to read and fill one step there.

## Publish and run

Every command reads its address and sign-in from your profile ([Install the command line](install-cli.md#sign-in)).

| Step | Command | What it does |
|---|---|---|
| Check | `opsai workflows validate workflow.yaml` | Lists every problem, each with its path, code, message and a suggestion |
| Save a draft | `opsai workflows apply workflow.yaml` | Creates or updates the draft; a file the newest version already holds changes nothing. A file from `opsai workflows export` is compared with the newest version first ([Keep an exported file](#keep-an-exported-file)) |
| Save a working copy | `opsai workflows save-copy <id> workflow.yaml` | Saves it as the workflow's working copy, problems and all, and makes no version; refused with `stale_base` when someone saved since the file was exported |
| See what changed | `opsai workflows diff <id> --from live --to working-copy` | Each step added, removed, changed (with its settings) or moved |
| Publish | `opsai workflows publish <id> --note "Ready"` | Requests the publish of the newest draft; a second person reviews it unless the team's publish policy says otherwise. With `--working-copy` it makes the next version from the working copy and requests its publish in one call, refused before any version is made while `publish-preview` lists a blocker |
| Run | `opsai workflows run <id> --input input.json --wait` | Starts a test run and waits for it to end; with `--wait` the command exits with an error when the run failed. `--live` makes a live run |
| Test from fixtures | `opsai workflows test <folder>` | Runs every fixture case in a folder |
| Look at a run | `opsai workflows inspect <run-id>`, `opsai workflows trace <run-id>` | The run, and its timeline step by step |
| Decide a task | `opsai workflows decide <task-id> approve` | Answers the human task a run waits on |
| Retry | `opsai workflows retry <run-id>` | Retries a stuck run from its last recorded step |
| Redrive | The console's **Retry** on a Failed run; `opsai runs bulk redrive --code tool_failed` | Runs a Failed or Stuck run again from the step that failed, once you have fixed the cause. In the console, **Retry** offers **Use v{N}** (the version the run started on) and **Use live** when a newer version is live. `opsai runs redrive <run-id>` fails today ([recovery and redrive](../security/recovery-and-redrive.md#what-you-cannot-do-yet)). Steps that finished return what they recorded and run nothing. A failed write is sent again, on its earlier approval, only when its answer proves it did nothing; any other is settled by the gateway's record first ([recovery and redrive](../security/recovery-and-redrive.md)). `bulk` redrives or cancels every run of your team that a filter matches (workflow, kind, code, time) |
| Replay, fork, evaluate | `opsai workflows replay`, `fork`, `eval` | Planned |

### Keep an exported file

`opsai workflows export` writes `base` in the file: the version and digest it was read at. `apply` and `save-copy` send
it, so a change someone else saved since is never written over.

The file is YAML. To keep it as JSON, run `opsai workflows export <id> --format json`.

| When | What happens |
|---|---|
| You apply the file | The command writes the new version and digest into `base` and changes nothing else in the file, so you can edit it and apply it again. If the file cannot be written, the version is still stored, the command exits 0, and one line says what to set `base` to |
| You pipe the file in (`cat workflow.yaml \| opsai workflows apply /dev/stdin`) | It is compared the same way. There is no file to write the new `base` in, so export again before the next edit |
| You save it as a working copy | `base` also keeps `copy`, the digest of that copy, for your next `save-copy` |
| Someone saved a newer version since | Nothing is stored and the command exits 3. Export to another file and carry your change over, or remove `base` to replace the newest version. Exporting over the file you edited loses your change |
| Someone has unpublished changes in the console | The apply goes ahead. Their working copy is kept as outdated: it was made on an older version |
| The file comes from another install | Remove `base`: it names a version of the install it was exported from |
| The file has no `base` | It is not compared, and replaces the newest draft. Keep a file this way when it lives in version control and a pipeline applies it |

From Python, it looks like this. TypeScript has the same method names on `ops.workflows`, and they take a parsed object or JSON:

```python
from ops_ai import OpsAI

ops = OpsAI.from_login()
check = ops.workflows.validate("workflow.yaml")
check.raise_for_errors()
draft = ops.workflows.apply("workflow.yaml")
ops.workflows.publish(draft["workflowId"], note="Ready")
run = ops.workflows.run(draft["workflowId"], input={"customerEmail": "ada@example.test"}, wait=True)
```

> [!NOTE]
> A new run is a test run unless you ask for a live one (`mode="live"`, or `--live`). A test run signs in with the
> app's sandbox account when it has one, and with its live account otherwise
> ([Tools and apps](apps.md#sign-in-methods)).

A run that an agent starts from a chat runs the live version. It is a test run when the chat is a test, such as the one in
an agent's Test panel, and a live run otherwise.

A run keeps the version it started on. Publishing a new version changes only the runs that start after it.

### Start a run in the console

<!-- site: steps -->
1. **Open the dialog.** Press **Start run** on the **Workflows** list or in the editor.
2. **Choose the kind of run.** Under each choice the dialog says which accounts the steps use, or why the choice is
   unavailable.
3. **Fill in the input.** Enter a JSON object, or fill the form when the trigger has one.
4. **Press Start run.** The run page opens. When the trigger has a form, the button carries the form's own action name.

| Choice | What runs | Accounts the steps use |
|---|---|---|
| **Test run** | The latest saved version, so a draft runs before anyone reviews it | Each app's sandbox account (the dialog calls it the test account), or its live account when it has none. A step that needs a person still opens a review. See [Tools and apps](apps.md#sign-in-methods) |
| **Live run** | The live version. It is greyed out until a version is live, and while the workflow is paused | Each app's live account |

The dialog opens on **Test run** for anyone who may edit workflows, so opening it never starts the live version by
mistake. A person who may start live runs and not edit workflows opens on **Live run**, the one choice they can start,
and **Test run** is greyed out with a note that a test run needs permission to edit workflows.

### Cancel a run

A run that has not ended can be cancelled from its page with **Cancel run**, or with `opsai runs cancel <run-id>`. The
person who started the run, or an admin or reviewer of its team, can do it. The dialog says what follows. No further step runs. A review the run was waiting on is withdrawn from **Reviews**, so
nobody is asked to decide a run that has stopped. A step already calling a system finishes that call.

The run page then reads **Cancelled** with the time it stopped, and the step it was waiting on shows as **Withdrawn**
on the run's canvas.

## Definition contents

A definition has an `id`, a `name`, a list of `nodes` and a list of `connections`. Each node has a `type`, a
`typeVersion`, its `parameters` and a stable `id`; each connection joins one node's output port to another's input.
`opsai workflows types` lists the step types; `opsai workflows type <id>` prints one type's ports and parameter
schema.

## Troubleshooting

| What you see | Where | What to do |
|---|---|---|
| The graph is invalid | `validate` lists each problem with `path`, `code`, `message` and `suggestion` | Fix the node or field it names |
| 409 `not_live` | A live run of a workflow with no published version | Publish first |
| 422 on start | The input does not match the request trigger's schema | Send the trigger's required fields |
| A step was refused | `run.error`, and `run.failure.nodeId` names the step | Fix the tool, the mapping or the input |
| `status=waiting` with a `taskId` | The run waits for a person | Decide it in Human Tasks, or `opsai workflows decide <task-id> approve` |
| **Test run** is greyed out and says it needs permission to edit workflows | Your role may start live runs and may not edit workflows | Start a live run, or ask an admin for the permission |
| **Live run** is greyed out | It reads "No version is live yet" or "Version N is live but paused" | Publish a version, or resume the workflow |

## Ways to start a run

| Start | Status |
|---|---|
| An API request, or an API key scoped to the team | Built |
| A hosted form: for team members in the console, or as a signed public link | Built |
| A batch: one run per row of a CSV or JSON file | Built |
| A team mailbox | Built |
| An event from another service | Built |
| A parent workflow | Built |
| A chat, from the assistant's start card or an agent that has the workflow as a tool | Built |
| A due time on the platform clock; the same key runs once | Built |
| A recurring schedule on a trigger (every N minutes, hours or days, on chosen weekdays) | Built |
| A signed incoming webhook, polling another system | Planned |

## Run a workflow on a schedule

In the console, see [Schedule a workflow or an agent](schedule-a-workflow.md). From a terminal or a script:

A workflow that starts with the Schedule trigger can run by itself: every 15 minutes, every day at 07:30, or weekdays
between 07:00 and 18:00 in a time zone. The schedule is saved on the trigger step, outside the workflow's versions, so
it applies to the live version at once with no publish. A tick whose last scheduled run is still going is skipped and
shown in the trigger's log with the reason. Pause stops the ticks; Resume waits for the next slot. A scheduled run
sends only `dueAt`, so the trigger's input schema may require nothing else (a save naming another field is refused with
422), and the workflow needs a team. The shortest interval is the install's `schedule_floor_minutes`, 5 by default, and a rule under it is refused with "At least 5 minutes on this install.";
raising it leaves saved schedules running, and each is refused at its next save. After the clock was down, the latest
slot runs once, marked late, if it is within half the smaller gap to the slot before or after it (and at least 90
seconds); an older one is shown as missed. A rule saved just before its slot runs that slot. Reading a schedule needs the right to view the team's workflows; clearing one works even when a newer version
dropped the step, and the workflow's view says when a schedule is idle and why.

From a script or a terminal (`step` is the trigger step's id):

```bash
opsai workflows schedule kinds                                  # the rule kinds and their labels
opsai workflows schedule preview --kind every --set every=15 --set unit=minutes --set tz=Europe/London
opsai workflows schedule save held_wires --step start --kind every \
  --set every=15 --set unit=minutes --set start=07:00 --set tz=Europe/London \
  --set 'days=["mon","tue","wed","thu","fri"]'
opsai workflows schedule show held_wires --step start           # the rule in words, the next runs, the last outcome
opsai workflows schedule clear held_wires --step start
```

`--rule '{"kind": "every", ...}'` (or `@file.json`) passes the whole rule instead of `--kind` and `--set`. Each
`--set` value is read as JSON when it parses, otherwise as text. The words and next runs come from the server, so the
console and the command line say the same thing.

## Expected result

A run ends with an outcome you named, and its timeline shows every step with its input and output. A step that needs a
person pauses the run at no cost until they decide. A new version changes only the runs that start after it.

## Next

<!-- site: cards -->
- **[Build with Ops AI](build-with-ops-ai.md)**: Work through nineteen example workflows, from mapping one field to a child workflow per record.
- **[Workflow examples](examples/workflows.md)**: Check, publish, run, decide and fix a workflow in Python, TypeScript and the command line.
- **[Human tasks and approvals](human-tasks.md)**: Pause a run for a person.
- **[Cases](cases.md)**: Open a case from a run.
- **[Agents](agents.md)**: Add an agent step, or give a workflow to an agent as a tool.
