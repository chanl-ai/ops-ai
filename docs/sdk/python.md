# Python SDK

Status: current.

A nightly job collects the day's disputed card charges and has to start a dispute workflow for each one. Some of those
runs stop at a Human task, where a disputes lead approves a credit, and your job needs to know how each run ended. The
Python SDK, version 1.0.0, starts the runs, waits for them and decides their tasks, and it works with agents, cases,
tools, knowledge and files as one person acting in one team.

## Start a workflow from a script

<!-- site: steps -->
1. **Install the package.** With a company package mirror, run `pip install ops-ai`. To install from a clone of the repository instead, [Install the CLI](../guide/install-cli.md) shows how; it installs the same package. The package is not on the public package index yet, which is planned.
2. **Create an API key.** In the console, open Settings › Team › API keys, in the team the script acts in, and give the
   key the `write` scope, because starting a run is a write.
3. **Start a run and wait for it.** The run ends, or stops at a Human task, a step that waits for a person to decide.

```python
from ops_ai import OpsAI

ops = OpsAI(api_key="ok_...", base_url="https://ops.example.com", team="team_claims")

started = ops.runs.start(
    "wf_card_dispute",
    input={"cardholder": "Jordan Example", "amount": "120.00"},
    runKey="disputes-2026-11-28-4417",  # a second start with this key is the same run
    mode="test",
)
run = ops.runs.wait(started["runId"])  # returns when the run ends or stops at a human task
if run.get("taskId"):
    ops.tasks.decide(run["taskId"], "approve", reason="Within the lead's limit.")
    run = ops.runs.wait(started["runId"])
print(run["status"], run.get("outcome"))
```

The script above follows the path below. A run that worked prints `succeeded` and the outcome the workflow's End step set.

<!-- site: sequence caption="A nightly dispute job starts a run, decides its Human task as the person on it, and reads how it ended" -->
1. **Script → Ops AI**: Starts the run with a run key
   - A second start with the same key is the same run.
2. **Ops AI → Script**: `wait` returns when the run stops at a Human task, with its `taskId`
3. **Script → Ops AI**: Decides the task, as the person on it or a script acting as that person
4. **Ops AI → Script**: The second `wait` returns `succeeded` and the outcome

`runs.stream(run_id)` gives the run's events as they happen instead of polling.

`runs.start` starts a live run unless you pass `mode="test"`, so a script that is still being tried out should say
`test` as above. `opsai runs start` and `workflows.run` default to a test run instead.

## Make a restarted job safe

Without a run key, a job that is restarted after a crash or run twice starts a second run of the same dispute. Without `check=True` on
`wait`, a failed run comes back as an ordinary dictionary, and a script that only checks for `taskId` treats it as
finished. The sections below show how to avoid both.

## Connect to your install

| Setting | Argument |
|---|---|
| Address of the deployment | `base_url` |
| API key (or a person's token, `access_token`) | `api_key` |
| Team the calls act in | `team` |

`OpsAI(api_key=..., base_url=...)` uses only what you pass. It reads no `OPS_*` variables, and with no credential it
raises `MissingCredential`. A script that keeps its key in the environment reads it itself:
`OpsAI(api_key=os.environ["OPS_API_KEY"], base_url=os.environ["OPS_BASE_URL"])`. An address that holds a user name or a
password, as in `https://name:password@...`, or that cannot be read is refused with a `ValueError`: the key goes in
`api_key=`.

`OpsAI.from_login()` uses the sign-in that `opsai login` saved (`OpsAI.from_login("builder")` names another profile),
and `base_url=` or `team=` passed beside it win over the saved ones. When a saved login holds both a person's token and
an API key, the token is sent and the key is not, as in the TypeScript SDK. On an install with no proxy in front,
pass `services={"agents": "<address>", ...}` with each area's own address. Calls time out after 30 seconds, and
`timeout=` and `max_retries=` change that.

`OpsAI.anonymous(base_url)` sends no credential and no team, for the routes that need none, such as sign-in. On a local
dev stack, a saved profile marked `"anonymous": true` holds no key or token and sends only its team. `from_login`
refuses it when any address it reaches is not `127.0.0.1`, `localhost` or `::1`. A profile with no key, no token and
no mark raises `MissingCredential`, which names both fixes.

Several programs can use one saved sign-in at once, in Python, TypeScript or `opsai`. To renew the session or save the
file, each takes the lock file `config.json.lock` beside it, and reads the pair another program saved before it spends
the refresh token. Where no lock file can be made, or no file can be moved over the saved one (one file mounted on its
own), the file is written in place. A running program does not change person: after someone else signs in to its
profile, its next renewal raises `Unauthorized` with the code `sign_in_changed`. A profile saved by an earlier `opsai`
does not say who signed in, so any new sign-in to it stops a running program the same way: start the program again.
The exception is an earlier `opsai` that signs someone else in to a profile a newer one saved: it leaves the old name
there, so a running program can go on as the new person. Update `opsai` everywhere the profile is used.
`opsai logout` ends a profile's sign-in on the server and removes its tokens. Sharing a saved sign-in was not
tried on Windows.

To act as a person instead of a key, `OpsAI.sign_in(email, password, team=...)` returns a client that renews its session
on its own, and `ops.with_team("team_lending")` returns a client for the same credential in another team.

## What the client offers

| Attribute | Verbs |
|---|---|
| `agents`, `cases`, `knowledge` | `list(**filters)`, `get(id)`, `create(body)` |
| `workflows`, `files`, `guardrails`, `widgets`, `case_types`, `task_types` | `list(**filters)`, `get(id)` |
| `workflows` batches | `batches(workflow_id, sort_order=)` walks a workflow's batches (spreadsheet rows or a watched folder's checks), newest first; `get_batch(id)` is one batch's counts and rows, failed first; `retry_batch(id)` starts its failed runs again (`workflows.edit`) and counts the files a retry cannot run; `batch_csv(id)` is its results as CSV text. `opsai workflows batches <workflow>`, `opsai batches get <batch> --json`, `opsai batches retry <batch>` and `opsai batches csv <batch> --out results.csv` do the same from the shell |
| `skills` | `list`, `get`, `create`, `save_draft(id, fields, note=, base=)`, `publish(id, note=)`, `references(search, for_skill=)` |
| `threads` | `list`, `get` (the thread's state), `create`, `inbox(thread_id)` |
| `teams` | `list` |
| `runs` | `list`, `get`, `start`, `wait`, `stream`, `cancel`, `retry` (a stuck run, from its last step), `redrive` (a failed or stuck run, from its failed step; it raises `TypeError` today, so call `ops.raw.agents.runs_redrive_engine(run_id, {"version": "pinned"})` or `"live"` instead), `bulk(action, **filter)` (redrive or cancel every run a filter matches) |
| `jobs` | `list(state=, kind=, team=, since=, search=, page=, page_size=)` (one page of background jobs; `team="all"` for every team; `unreachable` names the services that did not answer), `counts`, `get`, `retry`, `cancel`. A retry or cancel is sent once |
| `tasks` | `list`, `get`, `decide`, `approve(task, decision=, password=, approval_id=)` (a held chat write is the chat's thread id; it asks the approver to confirm first; `approval_id`, the task's `approvalId`, names the approval: 409 `approval_changed` when it is no longer the latest, 409 `already_decided` when the latest was decided otherwise; the same decision again answers 200) |
| `chat` | `agents()`, `start(agent)`, `say(thread, text)` (streams the reply), `get`, `threads`, `remove`: the chat screen's calls |
| `models` | `aliases()`, `providers()`, `keys()` and the other model-setup calls an account admin uses (the TypeScript SDK has none) |
| `knowledge.search(body)` | Search knowledge bases |
| `ops.upload(name, content, mime=, purpose=)` | Upload a file |
| `raw.<service>.<operation>()` | Every other public operation, by its name in the API reference |

`list` walks every page, 50 rows at a time, so a loop over it sees every row. Each call returns the response's data as a
dictionary typed from the API reference.

### Authoring and running workflows

`ops.workflows` also holds the verbs the `opsai workflows` command is built on: `validate(definition)`, `plan`, `apply`,
`export`, `save_working_copy`, `diff`, `publish_preview`, `publish`, `pause`, `resume`, `archive`, `run(id, input=,
mode="test", wait=False)`, `batch`, `start_batch`, `forms` and `test(folder)`. `replay` and `fork` raise
`NotImplementedError`, because they are planned. `apply(definition, base=)` takes the `version` and `digest` of the
workflow as last read and raises `StaleBase` when a newer draft was saved since. A file that `opsai workflows export`
wrote holds them under `base`, and `apply` sends those when you pass none; only the
command writes the new ones back. `ops.agents` has `apply`, `update`, `publish`, `test`, `chat`, `run`,
`eval` and the verbs that appear in [Build an agent](../guide/use-cases/build-an-agent.md).

## Listing with filters and pages

Every list takes the shared query: `page`, `page_size` (at most 50), `search`, `sort_by`, `sort_order` (`asc` or `desc`),
`ids` and the list's own filters, which take a list of values. The nouns' `list` passes them on and follows every page.
A `raw` operation returns one page as a dictionary with `data`, `pagination` and `facets` (counts per filter value), and you read
`pagination["hasNext"]` to go on. The [HTTP API](../reference/http-api.md#how-a-call-is-shaped) page describes the query
and the reply.

A list's own filters are the ones its operation declares, and the knowledge lists declare none yet.
`ops.knowledge.list(...)` and `ops.raw.kb.sources_list(...)` take the shared query only, so to keep the bases made from
one template, or the sources of one type or status, list them and filter the rows in your code:

```python
paused = [s for s in ops.raw.kb.sources_list(page_size=50)["data"] if s["status"] == "paused"]
```

```python
page = ops.raw.agents.agents_list(page=1, page_size=20, sort_by="name", sort_order="asc", search="claims")
for agent in page["data"]:
    print(agent["name"])
if page["pagination"]["hasNext"]:
    more = ops.raw.agents.agents_list(page=2, page_size=20, sort_by="name", sort_order="asc", search="claims")
```

## Apps, tools and the team's setup

The Apps area uses the words on the Apps page. An app is named by its id there (`plugin:<id>`, `builtin:<name>`, or a
custom app's connection id), and an account is a connection id.

| Attribute | Verbs |
|---|---|
| `apps` | `list(connected=, search=, ids=)`, `get(app)`, `turn_on(app, **fields)`, `turn_off(app)`, `give_assistant(app)` (the team's assistant gets the app's read tools), `users(app)` (who uses its tools), `people(app=, state=, search=)` (each person's sign-ins), `end_sign_in(app, person, account=)`, `add_custom(kind, name, base_address=, auth_kind=, settings=, secrets=)` |
| `credentials` | `list()`, `get(credential)`, `create(app, client_id=, client_secret=, name=, scopes=)` (the team's own client for an app), `replace_secret(credential, client_secret)`, `set(app, credential, account=)` (sign an account in with that client, or with `None` for Ops AI's app), `test(app, account=)` and `finish(app, state=, code=, account=)` (Test with my account) |
| `accounts` | `add(app, name, sandbox=)`, `connect(app, account=, team=)`, `test(app, account=, team=)`, `make_default(app, account)`, `mine()`, `set_key(account, key)`, `remove(account)` |
| `tools` | `list(app)`, `run(app, tool, input, real=)` (Mock reaches nothing; Real is the gateway's call, as a test run unless you pass `environment=`); with no app, `list` and `get` are the tool modules' |
| `tools` (modules) | `discover(spec_url)`, `import_openapi(module, spec_url, operations=)`, `request_review(module)`, `review_of(detail)` and `decide_review(review, decision)` (Security's answer; `approved` publishes), `create_module(name, display_name)`, `publish_version(module)`, `publish(fn, name=, note=)` (uploads a function marked `@tool` as a code tool; `ops_ai.ToolRefused` before any request when the function reads names defined beside it or asks for secrets), `run_module(module, tool, input, real=)` |
| `secrets` | `list()`, `create(name, value, teams=)`, `rotate(name, value)`, `rename(name, new_name)`, `delete(name)`; no answer carries a value |
| `policies` | `get(key)`, `set(key, value)`: the team's policies a Security admin changes, such as `toolWritesNeedApproval` (use `with_team` to act in another team) |
| `files.watches` | `list()`, `get(id)`, `add(name, plugin=, source=, values=, connection_id=)`, `change(id, name=, values=)`, `delete(id)`, `check(id, wait=seconds)`, `events(id, after=)`: the team's watched folders, which copy an app's folders into Files. Adding, changing, checking and deleting need watches.manage (Admin, Builder). `opsai files watch list \| show \| add \| check \| events \| delete` calls the same methods |
| `files.written` | `create(title, kind=, pieces=)`, `get(id, revision=)`, `edit(id, ops, base_revision=)`, `list(search=, kind=, owner=, deleted=)`, `delete(id)`, `undelete(id)`, `undo(id, turn, base_revision=)`, `from_template(template, title=, fields=, options=)`, `save_as_template(id, name)`, `export(id, format, wait=)`, `download(id, export_id)`, `exports(id)` and `templates` (`list`, `get`, `compose`, `load`, `delete`): documents, decks and sheets made of pieces. `opsai files written` and `opsai files template` call the same methods. Each edit names a `turnId` or a `sittingId`. An edit that names a piece written since raises `stale_piece`. Only a signed-in person writes one; an API key and a service token are refused |
| `egress` | `list()`, `allow_host(host)`, `allow_range(cidr)`, `remove_host`, `remove_range`; Security admins only |
| `agents` | `update(id, fields, base=)` (saves fields on the draft, naming the copy last read; refused with `stale_base` when it has been saved since; a `brief` with one field per heading (`purpose`, `goal`, `howToAnswer`, `handOff`, `examples`, `never`, `success`) is saved as the spec's sections and replaces the agent's instructions), `tool_options(search)` (what may be granted), `grant_tools(id, tools)` (kept beside the ones it holds), `references(search, for_agent=)` (what a brief can mention with `@`), `add_reference(id, kind, ref_id)` (grants it as a new draft; a skill brings its tools and knowledge bases), `publish_check(id)` (what stops the draft from publishing, each with its field). `spec(id)` (the agent as a spec document with its version and digest), `validate_spec(spec)`, `diff(id, spec, against=)`, `save_spec(id, spec, base=)` (raises `StaleBase` when the agent was saved after `base`), `apply_spec(spec)` (creates, saves, or answers `unchanged`), `export(id)`, `set_governance(id, owner=, sponsor=, data_class=)` (the agent's owner, sponsor and declared data class; an argument left out stays, `None` clears it), `draft(description, ...)` (a spec drafted from a description, nothing saved), `try_spec(spec, say)` (one test turn of an unsaved spec; a write never runs), `loops()` (the loop kinds a spec may name), `eval(id, cases=None)` (runs the saved cases, or scores the ones you pass); `apply` sends an `apiVersion: ops.ai/v2` file to `apply_spec`. For older files, `apply` carries `brief`, `promptMode` and `patterns`: a file with a `brief` has its role and instructions written from it |
| `resources` | `list(app)`, `plan(resources)`, `add(resource)` (a copy in the team), `update(copy)`, `remove(copy)` |
| `usage` | `list(**filters)`: this team's tool calls, newest first; `every(**filters)` pages through all of them |

## Knowledge, templates and connectors

| Attribute | Verbs |
|---|---|
| `knowledge` | `add_base(name, owner=)`, `add_source(name, kb_ids, type="push")`, `add_page(kb_id, title, text)` (the same title saves a new version), `refresh(kb_id, failed_only=False)` (syncs every source: `runs`, and `skipped` with each reason), `push(source_id, name, title=, text=, url=)` (the same name and text again answers `unchanged`; `url` is optional, the page the item came from, which an answer that cites it links to), `text(item_id, *, page=None)` (an item's text, section by section), `card(item_id)` (what the document is and its claims). See [Read the text from code](../guide/knowledge.md#read-the-text-from-code) |
| `templates` | `list(kind=, source=)`, `install(template, kind=, **fields)`: the team's own copy of a template |
| `me.connectors` | `list()`, `connect(app, link=, account=, team=)` (returns `authorizeUrl`), `finish(state, code, error=)`, `accounts()`, `disconnect(app, account=)` |

```python
base = ops.knowledge.add_base("Branch procedures", owner="branch.ops@harborpine.example")
source = ops.knowledge.add_source("Policies", [base["id"]])
ops.knowledge.push(
    source["id"], "fees/overdraft", title="Overdraft fees", text="Fees are waived on the first day.",
    url="https://intranet.harborpine.example/fees/overdraft",
)

made = ops.templates.install("plugin:opsai.starters:doc-coauthoring")  # made["created"] is True the first time

start = ops.me.connectors.connect("Person desk")  # open start["authorizeUrl"] in a browser
ops.me.connectors.finish(state, code)             # the state and code in the address the browser returned to
```

## Run a workflow on a schedule

```python
step = "start"                                           # the Schedule trigger step's id
ops.workflows.schedules.kinds()                          # each rule kind, its label and the JSON Schema of its fields
ops.workflows.schedules.preview(kind="every", every=15, unit="minutes", tz="Europe/London")  # words and next runs
ops.workflows.schedules.save("held_wires", step, kind="every", every=15, unit="minutes", start="07:00", tz="Europe/London")
ops.workflows.schedules.show("held_wires", step)         # the rule, its words, next runs, last outcome and its reason, the saver's name, last run id and idle code (changedByName, lastOutcomeReason, lastRunId, idleCode)
ops.workflows.schedules.clear("held_wires", step)
```

A kind's own fields go in as keywords. A save applies at once to the live version, and it is refused (422, naming the
field) for a rule under the install's shortest interval or a trigger whose input schema needs more than `dueAt`.
`ops.workflows.schedule(id, due_at=...)` is separate: it starts one live run at one time, and a repeated `key` is one run.

## Correct a document read

A read of a document type with groups and lists is corrected one leaf, cell or row at a time. Each call names the
`revision` it was made against and answers the extraction with a new one; a stale revision raises `Conflict` (409) and
writes nothing, so a repeated add adds one row. After each call the type's checks and the verdict are worked out again,
with no model call, and the original stays in `corrections`.

```python
from ops_ai import Conflict

docs = ops.raw.documents
read = docs.documents_get_extraction(extraction_id)
rev = read["revision"]
# A cell: the path goes in the body, the field it is under in the address.
read = docs.documents_correct_field(extraction_id, "line_items", {"path": "line_items[0].amount", "value": "5.50", "revision": rev})
# A row the reader missed, at index 4 (the list's length adds it last).
read = docs.documents_add_row(extraction_id, {"list": "line_items", "index": 4, "cells": {"description": "Fee", "amount": "-1.00"}, "revision": read["revision"]})
# Leaves checked and found right; a group's or list's path confirms everything under it.
read = docs.documents_confirm_fields(extraction_id, {"paths": ["invoice"], "revision": read["revision"]})
try:
    docs.documents_remove_row(extraction_id, {"list": "line_items", "index": 1, "revision": rev})
except Conflict:
    read = docs.documents_get_extraction(extraction_id)  # someone changed it: read it again before removing
print(read["summary"]["checksFailed"], [(c["field"], c["action"]) for c in read["corrections"]])
```

A path that names nothing, a column the list does not have, or a row index past the end raises `BadRequest`; another
team's extraction raises `NotFound`. Correcting needs the `documents.edit` permission in the extraction's team.

## Split a document packet

Call `documents_start_split` to split a file that holds several documents. The call answers at once with a queued
split, so call `documents_get_split` until its `status` is `done` or `failed`. `typeIds` lists the document types the
split may name; leave it out to allow every type your team has. To change the layout, call `documents_move_pages` with
the whole new layout and the `revision` you read. If the revision is stale, the call raises `Conflict` (409) and
writes nothing. To read one document again, call `documents_read_segment` with the split's id and the document's `id`
from `segments`.

```python
import time

docs = ops.raw.documents
split = docs.documents_start_split({"fileId": file_id, "typeIds": ["bank_statement", "pay_stub", "w2"]})
while split["status"] in ("queued", "running"):
    time.sleep(2)
    split = docs.documents_get_split(split["id"])
if split["status"] == "failed":
    raise RuntimeError(split["error"]["code"])
split = docs.documents_move_pages(split["id"], {
    "revision": split["revision"],
    "segments": [
        {"typeId": "bank_statement", "pages": [1, 2, 3, 4]},
        {"typeId": "pay_stub", "pages": [5, 6]},
        {"typeId": "w2", "pages": [7]},
    ],
})
print([(s["typeId"], s["pages"], s["readState"]) for s in split["segments"]])
split = docs.documents_read_segment(split["id"], split["segments"][0]["id"])
```

The layout is the one for the seven-page example packet in the guide. A layout that leaves a page out, repeats one or
names a type your team does not have is refused with 422 and `partition_invalid`.

Call `documents_file_splits(file_id=…)` to list a file's splits, newest first; `current` is false on a split of an
earlier version of the file. Call `documents_split_differences` with the split's id to list the values its documents
do not agree on, each with its document and page.

Starting a split needs `documents.run`, showing one needs `documents.view`, and moving pages or reading a document
needs `documents.edit`, each in the file's team. [Split a document packet](../guide/use-cases/split-a-document-packet.md)
has the fields of a row, the `split.finished` event and the limits.

## The command line

`opsai` ships with this package and uses the same saved sign-in as `OpsAI.from_login(...)`. Every area and verb is on
[the opsai command line](../reference/cli.md) page.

Moving from 0.1.0: see [Upgrading to 1.0.0](upgrading.md#upgrade-to-100).

## When a call is refused

A refused call raises a subclass of `OpsError` with `status`, `code`, `message`, `request_id`, `details`, `kind` and
`retryable`: `BadRequest` (400, 422), `Unauthorized` (401), `Forbidden` (403), `NotFound` (404), `Conflict` (409),
`RateLimited` (429) and `ServerError` (5xx). The fields come from the API's one error body, described on the
[HTTP API](../reference/http-api.md#how-a-call-is-shaped) page. Branch on `code`, and quote `request_id` when asking for
help. `kind` is `input`, `refused`, `upstream`, `timeout` or `internal`.

A run that failed raises `RunFailed` from `ops.runs.wait(run_id, check=True)`, with `kind`, `code`, `message` (for the
builder), `user_message` (safe to show a customer), `retryable`, `retry_after`, `trace_id`, `step`, `attempt` and `of`.
Without `check=True` the failed run is returned and its `failure` holds the same fields. The `opsai` command prints one
line for either and exits with a status per kind: input 2, refused 3, upstream 4, timeout 5, internal 6.

```python
from ops_ai import NotFound

try:
    ops.agents.get("agt_missing")
except NotFound as e:
    print(e.status, e.code, e.request_id)
```

Reads are retried twice, with a growing pause, on 429, 500, 502, 503 and 504. A write is retried only when its route takes
an idempotency key and the call sends one. Waiting with `runs.wait` stops after 600 seconds with a `TimeoutError`
unless you pass `timeout=`.

## Asynchronous use

`AsyncOpsAI` has the same attributes with every call awaited, and `list` is an async iterator.

## Next

<!-- site: cards -->
- **[TypeScript SDK](typescript.md)**: The same client for Node and the browser.
- **[HTTP API](../reference/http-api.md)**: The routes under every call, for `raw` operations.
- **[Upgrading to 1.0.0](upgrading.md#upgrade-to-100)**: Paging, closed bodies and the one error format.
