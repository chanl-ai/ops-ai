# TypeScript SDK

Status: current.

Your back-end service in Node, or a page in the browser, has to start a dispute workflow when a customer files a claim,
and then show the person where the run stands. The TypeScript SDK, version 1.0.0, starts the runs, waits for them and
decides their Human tasks, and it works with agents, cases, tools, knowledge and files as one person acting in one team.
It needs Node 20 or newer, and every operation's arguments and answer are typed from the API reference.

## Start a workflow from your service

<!-- site: steps -->
1. **Install the package.** With a company registry, run `npm install @chanl-ai/ops-ai`. Without one, build the package from a clone of the repository and install the built folder in your project. The package is not on the public npm registry yet, which is planned.
2. **Create an API key.** In the console, open Settings › Team › API keys, in the team the service acts in, and give the
   key the `write` scope, because starting a run is a write.
3. **Start a run and wait for it.** The run ends, or stops at a Human task, a step that waits for a person to decide.

```ts
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = new OpsAI({ apiKey: 'ok_...', baseUrl: 'https://ops.example.com', team: 'team_claims' });

const started = await ops.runs.start('wf_card_dispute', {
  input: { cardholder: 'Jordan Example', amount: '120.00' },
  runKey: 'disputes-2026-11-28-4417', // a second start with this key is the same run
  mode: 'test',
});
let run = await ops.runs.wait(started.runId);       // when the run ends or stops at a human task
if (run.taskId) {
  await ops.tasks.decide(run.taskId, 'approve', { reason: "Within the lead's limit." });
  run = await ops.runs.wait(started.runId);
}
console.log(run.status, run.outcome);
```

The code above follows the path below. A run that worked prints `succeeded` and the outcome the workflow's End step set.

<!-- site: sequence caption="A claims service starts a run, decides its Human task as the person on it, and reads how it ended" -->
1. **Service → Ops AI**: Starts the run with a run key
   - A second start with the same key is the same run.
2. **Ops AI → Service**: `wait` resolves when the run stops at a Human task, with its `taskId`
3. **Service → Ops AI**: Decides the task, as the person on it or a service acting as that person
4. **Ops AI → Service**: The second `wait` resolves with `succeeded` and the outcome

`for await (const event of ops.runs.stream(runId))` gives the run's events as they happen.

`runs.start` starts a live run unless you pass `mode: 'test'`, so code that is still being tried out should say `test` as
above. `opsai runs start` and `workflows.run` default to a test run instead.

## Make a restarted service safe

Without a run key, a service that restarts after a crash starts a second run of the same claim. Without `check: true`
on `wait`, a failed run comes back as an ordinary object, and code that only checks for `taskId` treats it as finished.
`runs.wait(runId, { check: true })` throws `RunFailed` instead.

## Connect to your install

`new OpsAI({ apiKey, baseUrl, team })` uses only the options you pass. It reads no `OPS_*` variables, and with no
credential it throws `MissingCredential`. Code that keeps its key in the environment reads it itself:
`new OpsAI({ apiKey: process.env.OPS_API_KEY, baseUrl: process.env.OPS_BASE_URL })`. An address that holds a user name
or a password, as in `https://name:password@...`, or that cannot be read is refused with an error: the key goes in
`apiKey`. On an install with no proxy in front, pass `services: { agents: '<address>', ... }` with each area's own
address. Calls time out after 30 seconds, and `timeoutMs` and `maxRetries` change that.

`OpsAI.fromLogin('builder')` reads the sign-in `opsai login` saved under that name, and `OpsAI.fromLogin()` reads the
current one (Node only). A `baseUrl` or `team` passed as its second argument wins over the saved one. When a saved
login holds both an API key and a person's token, the token is sent and the key is not, as in the Python SDK.

`OpsAI.anonymous(baseUrl)` sends no credential and no team, for the routes that need none, such as sign-in. On a local
dev stack, a saved profile marked `"anonymous": true` holds no key or token and sends only its team. `fromLogin`
refuses it when any address it reaches is not `127.0.0.1`, `localhost` or `::1`. A profile with no key, no token and
no mark throws `MissingCredential`, which names both fixes.

Several programs can use one saved sign-in at once, in TypeScript, Python or `opsai`: a renewal takes the lock file
`config.json.lock` beside the saved file and reads the pair another program saved before it spends the refresh token.
After someone else signs in to the profile, a running program's next renewal throws `Unauthorized` with the code
`sign_in_changed`. A profile saved by an earlier `opsai` does not say who signed in, so any new sign-in to it stops a
running program the same way. The exception is an earlier `opsai` that signs someone else in to a profile a newer one
saved: it leaves the old name there, so a running program can go on as the new person. Update `opsai` everywhere the
profile is used. Sharing a saved sign-in was not tried on Windows.

To act as a person instead of a key, `await OpsAI.signIn(email, password, { team })` returns a client that renews its
session, and `ops.withTeam('team_lending')` returns a client for the same credential in another team.

## What the client offers

Most attributes match the [Python SDK](python.md#what-the-client-offers), with `list()` as an async iterator and
`raw.<service>.<operation>({ path, query, body })` for every other public operation. Verbs are camel case, and options
that Python takes as keywords go in an object.

| Area | Calls |
|---|---|
| Apps | `apps.turnOn(app, fields)`, `apps.addCustom(kind, name, { baseAddress })`, `accounts.makeDefault(app, account)`, `accounts.setKey(account, key)`, `tools.run(app, tool, input, { real })` |
| Credentials | `credentials.create(app, { clientId, clientSecret })`, `credentials.set(app, credentialId, { account })` |
| Tool setup | `tools.importOpenapi(module, specUrl, operations)`, `tools.createModule(name, displayName)`, `tools.decideReview(review, decision)`, `tools.runModule(module, tool, input)` |
| Team setup | `secrets.create(name, value)`, `egress.allowHost(host)`, `policies.set(key, value)` |
| Watched folders | `files.watches.add(name, { plugin, source, values })`, `files.watches.check(id, { wait })`, `files.watches.events(id, { after })` |
| Written documents | `files.written.create(title, { kind, pieces })`, `files.written.get(id, { revision })`, `files.written.edit(id, ops, { baseRevision, sittingId })` (every edit names its writer: `sittingId` for a person's stretch of typing, `turnId` for an agent's reply), `files.written.list({ search, kind, owner, deleted })`, `delete`, `undelete`, `undo`, `files.written.fromTemplate(template, { title, fields, options })`, `saveAsTemplate(id, name)`, `export(id, format, { wait })`, `download(id, exportId)`, `exports(id)` and `files.written.templates` (`list`, `get`, `compose`, `load`, `delete`): documents, decks and sheets made of pieces. An edit that names a piece written since is refused with `stale_piece`. Only a signed-in person writes one; an API key and a service token are refused |
| Workflow drafts | `workflows.apply(definition, base)`, where `base` is the `version` and `digest` of the workflow as you last read it. It throws `StaleBase` when someone saved a newer version since. Left out, nothing is compared. A file written by `opsai workflows export` holds `base` beside the definition: take it out of the object and pass it as the argument |
| Workflow batches | `workflows.batches(workflowId, { sortOrder })`, `workflows.getBatch(batchId)`, `workflows.retryBatch(batchId)`, `workflows.batchCsv(batchId)` |
| Agents | `agents.grantTools(id, toolIds)`, `agents.references(search, forAgent)`, `agents.addReference(id, kind, refId)`, `agents.publishCheck(id)`, `agents.spec(id)`, `agents.validateSpec(spec)`, `agents.diff(id, spec, against)`, `agents.saveSpec(id, spec, base)` (throws `StaleBase`), `agents.applySpec(spec)`, `agents.export(id)`, `agents.setGovernance(id, { owner, sponsor, dataClass })` (a field left out stays, `null` clears it), `agents.draft(description)`, `agents.trySpec(spec, say)`, `agents.loops()`, `agents.eval(id, cases)` |
| Tasks and runs | `tasks.approve(task, { password, approvalId })` (`approvalId`, from the task, names the approval: 409 `approval_changed` when it is no longer the latest, 409 `already_decided` when the latest was decided otherwise; the same decision again answers 200), `runs.redrive(runId)` (on the version the run started on), `runs.bulk(action, filter)` |
| Jobs | `jobs.list({ state, kind, team, since, search, page, pageSize })` (one page; `unreachable` names the services that did not answer), `jobs.counts()`, `jobs.get(id)`, `jobs.retry(id)`, `jobs.cancel(id)` |
| Files | `files.upload(name, content, { mime, purpose, idempotencyKey })`. The same bytes again answer with the file already stored, under its first name, as in Python; a knowledge file and any other file are kept as two. `idempotencyKey` is optional: name your own when a script deletes its files after each run |

The TypeScript client has a few gaps compared with the Python one. It has no `models` attribute, no `apps.giveAssistant`
and no `usage.every`. `workflows` has no `resume`, `batch`, `schedule` or `test`, and `agents` has no `resume`,
`run` or `schedule`. Use `raw` for those operations, or the `opsai` command line.

| Attribute | Notes |
|---|---|
| `agents` | `apply` of a plain definition creates a new agent each time in TypeScript, so call it once and keep the id, then change a draft with `update(id, fields)`. A `brief` in `fields` with one field per heading (`purpose`, `goal`, `howToAnswer`, `handOff`, `examples`, `never`, `success`) is saved as the spec's sections. A definition with `apiVersion: ops.ai/v2` is created, or saved on the agent with the same id or name |
| `caseTypes`, `taskTypes` | The Python names are `case_types` and `task_types` |
| `knowledge.push(sourceId, name, { title, text, url })` | The item goes in as an object. `url` is optional: the page the item came from, which an answer that cites it links to |
| `knowledge.text(itemId, page?)`, `knowledge.card(itemId)` | An item's text one page at a time, and its document card. The page is a positional argument, as in `text(itemId, 3)`, not a keyword ([Read the text from code](../guide/knowledge.md#read-the-text-from-code)) |
| `workflows.run(id, { input, mode, wait })` | Defaults to a test run; `wait: true` waits for the run |

## Listing with filters and pages

The shared query is `page`, `pageSize` (at most 50), `search`, `sortBy`, `sortOrder` (`asc` or `desc`), `ids` and the
list's own filters, which take an array. The nouns' `list` passes them on and follows every page. A `raw` operation
returns one page with `data`, `pagination` and `facets`, and you read `pagination.hasNext` to go on. The
[HTTP API](../reference/http-api.md#how-a-call-is-shaped) page describes the query and the reply, including `facets`, the counts per filter value.

A list's own filters are the ones its operation declares, and the knowledge lists declare none yet.
`ops.knowledge.list(...)` and `ops.raw.kb.sources_list(...)` take the shared query only, so to keep the bases made from
one template, or the sources of one type or status, list them and filter the rows in your code.

```ts
const page = await ops.raw.agents.agents_list({ query: { page: 1, pageSize: 20, sortBy: 'name', sortOrder: 'asc', search: 'claims' } });
for (const agent of page.data) console.log(agent.name);
if (page.pagination.hasNext) {
  const more = await ops.raw.agents.agents_list({ query: { page: 2, pageSize: 20, sortBy: 'name', sortOrder: 'asc', search: 'claims' } });
}
```

## Knowledge, templates and connectors

The same words as the [Python SDK](python.md#knowledge-templates-and-connectors), camel case:

```ts
const base = await ops.knowledge.addBase('Branch procedures', { owner: 'branch.ops@harborpine.example' });
const source = await ops.knowledge.addSource('Policies', [base.id]);
await ops.knowledge.push(source.id, 'fees/overdraft', {
  title: 'Overdraft fees',
  text: 'Fees are waived on the first day.',
  url: 'https://intranet.harborpine.example/fees/overdraft',
});

const made = await ops.templates.install('plugin:opsai.starters:doc-coauthoring');

const start = await ops.me.connectors.connect('Person desk'); // open start.authorizeUrl in a browser
await ops.me.connectors.finish(state, code);
const accounts = await ops.me.connectors.accounts();
```

## Run a workflow on a schedule

```ts
const step = 'start'; // the Schedule trigger step's id
await ops.workflows.schedules.kinds(); // each rule kind, its label and the JSON Schema of its fields
await ops.workflows.schedules.preview({ kind: 'every', every: 15, unit: 'minutes', tz: 'Europe/London' });
await ops.workflows.schedules.save('held_wires', step, { kind: 'every', every: 15, unit: 'minutes', start: '07:00', tz: 'Europe/London' });
await ops.workflows.schedules.show('held_wires', step); // the rule, its words, next runs, last outcome and its reason, the saver's name, last run id and idle code
await ops.workflows.schedules.clear('held_wires', step);
```

The rule is its `kind` and that kind's own fields. A save applies at once to the live version, and it is refused (422,
naming the field) for a rule under the install's shortest interval or a trigger whose input schema needs more than
`dueAt`.

Moving from 0.1.0: see [Upgrading to 1.0.0](upgrading.md#upgrade-to-100).

## Correct a document read

A read of a document type with groups and lists is corrected one leaf, cell or row at a time. Each call names the
`revision` it was made against and answers the extraction with a new one; a stale revision throws `Conflict` (409) and
writes nothing, so a repeated add adds one row. After each call the type's checks and the verdict are worked out again,
with no model call, and the original stays in `corrections`.

```ts
import { Conflict } from '@chanl-ai/ops-ai';

const docs = ops.raw.documents;
const path = { extraction_id: extractionId };
let read: any = await docs.documents_get_extraction({ path });
const rev: number = read.revision;
// A cell: the path goes in the body, the field it is under in the address.
read = await docs.documents_correct_field({ path: { ...path, key: 'line_items' }, body: { path: 'line_items[0].amount', value: '5.50', revision: rev } });
// A row the reader missed, at index 4 (the list's length adds it last).
read = await docs.documents_add_row({ path, body: { list: 'line_items', index: 4, cells: { description: 'Fee', amount: '-1.00' }, revision: read.revision } });
// Leaves checked and found right; a group's or list's path confirms everything under it.
read = await docs.documents_confirm_fields({ path, body: { paths: ['invoice'], revision: read.revision } });
try {
  await docs.documents_remove_row({ path, body: { list: 'line_items', index: 1, revision: rev } });
} catch (e) {
  if (!(e instanceof Conflict)) throw e;
  read = await docs.documents_get_extraction({ path }); // someone changed it: read it again before removing
}
console.log(read.summary.checksFailed, read.corrections.map((c: any) => [c.field, c.action]));
```

A path that names nothing, a column the list does not have, or a row index past the end throws `BadRequest`; another
team's extraction throws `NotFound`. Correcting needs the `documents.edit` permission in the extraction's team.

## Split a document packet

Call `documents_start_split` to split a file that holds several documents. The call answers at once with a queued
split, so call `documents_get_split` until its `status` is `done` or `failed`. `typeIds` lists the document types the
split may name; leave it out to allow every type your team has. To change the layout, call `documents_move_pages` with
the whole new layout and the `revision` you read. If the revision is stale, the call throws `Conflict` (409) and
writes nothing. To read one document again, call `documents_read_segment` with the split's id and the document's `id`
from `segments`.

```ts
const docs = ops.raw.documents;
let split: any = await docs.documents_start_split({ body: { fileId, typeIds: ['bank_statement', 'pay_stub', 'w2'] } });
while (['queued', 'running'].includes(split.status)) {
  await new Promise((r) => setTimeout(r, 2000));
  split = await docs.documents_get_split({ path: { split_id: split.id } });
}
if (split.status === 'failed') throw new Error(split.error.code);
split = await docs.documents_move_pages({
  path: { split_id: split.id },
  body: {
    revision: split.revision,
    segments: [
      { typeId: 'bank_statement', pages: [1, 2, 3, 4] },
      { typeId: 'pay_stub', pages: [5, 6] },
      { typeId: 'w2', pages: [7] },
    ],
  },
});
console.log(split.segments.map((s: any) => [s.typeId, s.pages, s.readState]));
split = await docs.documents_read_segment({ path: { split_id: split.id, segment_id: split.segments[0].id } });
```

The layout is the one for the seven-page example packet in the guide. A layout that leaves a page out, repeats one or
names a type your team does not have is refused with 422 and `partition_invalid`.

Call `documents_file_splits({ query: { fileId } })` to list a file's splits, newest first; `current` is false on a split of an
earlier version of the file. Call `documents_split_differences` with the split's id to list the values its documents
do not agree on, each with its document and page.

Starting a split needs `documents.run`, showing one needs `documents.view`, and moving pages or reading a document
needs `documents.edit`, each in the file's team. [Split a document packet](../guide/use-cases/split-a-document-packet.md)
has the fields of a row, the `split.finished` event and the limits.

## When a call is refused

A refused call rejects with a subclass of `OpsError` carrying `status`, `code`, `message`, `requestId`, `details`, `kind`
and `retryable`, the same classes as the [Python SDK](python.md#when-a-call-is-refused). The fields come from the API's
one error body, described on the [HTTP API](../reference/http-api.md#how-a-call-is-shaped) page. Reads are retried twice
on 429, 500, 502, 503 and 504, and a write only when its route takes an idempotency key and the call sends one.

```ts
import { NotFound } from '@chanl-ai/ops-ai';

try {
  await ops.agents.get('agt_missing');
} catch (e) {
  if (e instanceof NotFound) console.log(e.status, e.code, e.requestId);
}
```

## Next

<!-- site: cards -->
- **[Python SDK](python.md)**: Every attribute and verb, with the Python spelling.
- **[HTTP API](../reference/http-api.md)**: The routes under every call, for `raw` operations.
- **[Upgrading to 1.0.0](upgrading.md#upgrade-to-100)**: Paging, closed bodies and the one error format.
