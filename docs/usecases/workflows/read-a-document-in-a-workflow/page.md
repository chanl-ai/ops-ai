# Read a document in a workflow

Status: draft. In this example, a builder at a bank reads any document as full text or proposed fields, shares a workflow as a form, runs it once per row of a CSV and builds a two-source workflow from a description. It assumes a signed-in builder; the console steps use the demo's documents, the SDK and CLI steps run a customer check once per CSV row on a workflow of their own.

| Use case | |
|---|---|
| Id | `uc-568` |
| Area | Workflows |
| Runs | api, Python, TypeScript, CLI; console steps in `ui.mjs`; the api script is still in agents-service/scripts |
| Run it | `make usecase-test UC=uc-568` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder reads a 12-page document as full text or proposed fields, shares a workflow as a form, runs one per row of a CSV and sees the failed rows | ui | 31-41 | 31, 33, 36, 39, 40 |
| S2 | A developer runs a workflow once per row of an uploaded CSV, dry run first, and reads which rows failed | sdk, cli | 1-3 | 2, 3 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the workflows | Builder | the `builder` profile |

## Before you start

The ui layer starts its own stack on the scripted model with platform sign-in and signs in on the login page. The Python, TypeScript and CLI steps sign in as the builder profile on the stack the page starts and make their own workflow and file. Reading a document, sharing a form and building a workflow from a description are covered by the console steps and the api script; see Gaps. No real model is called.

```python tab="Python" tab-group="language"
import time
from ops_ai import OpsAI

builder = OpsAI(profile="builder")
CHECK = """
schemaVersion: 2
id: customer_check
name: Customer check
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Customer listed, parameters: {inputSchema: {type: object, required: [customerId, status], properties: {customerId: {type: string}, status: {type: string}}}}}
- {id: gate, type: ops.flow.if, typeVersion: 1, name: Marked bad, parameters: {conditions: [{left: "$.input.status", op: eq, right: bad}]}}
- {id: checked, type: ops.flow.end, typeVersion: 1, name: Checked, parameters: {outcome: checked}}
- {id: rejected, type: ops.flow.end, typeVersion: 1, name: Rejected, parameters: {outcome: rejected, result: failed}}
connections:
- {from: {node: start, port: payload}, to: {node: gate, port: in}}
- {from: {node: gate, port: "false"}, to: {node: checked, port: in}}
- {from: {node: gate, port: "true"}, to: {node: rejected, port: in}}
"""
CSV = b"customerId,status,notes\nCUS-5001,ok,renewal\nCUS-5002,ok,new\nCUS-5003,bad,duplicate\nCUS-5004,ok,renewal\n"
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const builder = new OpsAI({ profile: 'builder' });
const node = (id: string, type: string, name: string, parameters: object) => ({ id, type, typeVersion: 1, name, parameters });
const wire = (from: string, port: string, to: string) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });
const CHECK = {
  schemaVersion: 2,
  id: 'customer_check',
  name: 'Customer check',
  nodes: [
    node('start', 'ops.trigger.request', 'Customer listed', { inputSchema: { type: 'object', required: ['customerId', 'status'], properties: { customerId: { type: 'string' }, status: { type: 'string' } } } }),
    node('gate', 'ops.flow.if', 'Marked bad', { conditions: [{ left: '$.input.status', op: 'eq', right: 'bad' }] }),
    node('checked', 'ops.flow.end', 'Checked', { outcome: 'checked' }),
    node('rejected', 'ops.flow.end', 'Rejected', { outcome: 'rejected', result: 'failed' }),
  ],
  connections: [wire('start', 'payload', 'gate'), wire('gate', 'false', 'checked'), wire('gate', 'true', 'rejected')],
};
const CSV = 'customerId,status,notes\nCUS-5001,ok,renewal\nCUS-5002,ok,new\nCUS-5003,bad,duplicate\nCUS-5004,ok,renewal\n';
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
cat > customer-check.yaml <<'YAML'
schemaVersion: 2
id: customer_check
name: Customer check
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Customer listed, parameters: {inputSchema: {type: object, required: [customerId, status], properties: {customerId: {type: string}, status: {type: string}}}}}
- {id: gate, type: ops.flow.if, typeVersion: 1, name: Marked bad, parameters: {conditions: [{left: "$.input.status", op: eq, right: bad}]}}
- {id: checked, type: ops.flow.end, typeVersion: 1, name: Checked, parameters: {outcome: checked}}
- {id: rejected, type: ops.flow.end, typeVersion: 1, name: Rejected, parameters: {outcome: rejected, result: failed}}
connections:
- {from: {node: start, port: payload}, to: {node: gate, port: in}}
- {from: {node: gate, port: "false"}, to: {node: checked, port: in}}
- {from: {node: gate, port: "true"}, to: {node: rejected, port: in}}
YAML
printf 'customerId,status,notes\nCUS-5001,ok,renewal\nCUS-5002,ok,new\nCUS-5003,bad,duplicate\nCUS-5004,ok,renewal\n' > customers.csv
```

## Steps

### 1. The check workflow is live and the CSV is uploaded

```python tab="Python" tab-group="language"
# A batch starts one run per row, so the workflow it runs must be live before the file is chosen.
builder.workflows.apply(CHECK)
builder.workflows.publish("customer_check")
sheet = builder.upload("customers.csv", CSV, mime="text/csv", purpose="case_attachment")
assert sheet["id"].startswith("fil_")
```

```ts tab="TypeScript"
// A batch starts one run per row, so the workflow it runs must be live before the file is chosen.
await builder.workflows.apply(CHECK);
await builder.workflows.publish('customer_check');
const sheet: any = await builder.files.upload('customers.csv', new TextEncoder().encode(CSV), { mime: 'text/csv', purpose: 'case_attachment' });
assert.ok(sheet.id.startsWith('fil_'));
```

```bash tab="CLI"
# A batch starts one run per row, so the workflow it runs must be live before the file is chosen.
opsai workflows --json apply customer-check.yaml > /dev/null
opsai workflows --json publish customer_check > /dev/null
SHEET=$(opsai files upload customers.csv --purpose case_attachment --json | jq -r .id)
test "${SHEET#fil_}" != "$SHEET"
```

### 2. A dry run shows the rows and starts nothing

```python tab="Python" tab-group="language"
# The dry run is the chance to see the header mapped to the workflow's inputs before four runs start.
plan = builder.workflows.start_batch("customer_check", sheet["id"], dry_run=True)
assert plan["rows"] == 4 and "notes" in str(plan["ignored"]) and not list(builder.runs.list(workflow_id=["customer_check"]))
```

```ts tab="TypeScript"
// The dry run is the chance to see the header mapped to the workflow's inputs before four runs start.
const plan: any = await builder.workflows.startBatch('customer_check', sheet.id, { dryRun: true });
const before = await Array.fromAsync(builder.runs.list({ workflow_id: ['customer_check'] }));
assert.ok(plan.rows === 4 && JSON.stringify(plan.ignored).includes('notes') && before.length === 0);
```

```bash tab="CLI"
# The dry run is the chance to see the header mapped to the workflow's inputs before four runs start.
opsai workflows --json batch-start customer_check --file-id "$SHEET" --dry-run | jq -e '.rows == 4 and (.ignored | tostring | contains("notes"))'
opsai runs --json list --workflow customer_check | jq -e 'length == 0'
```

### 3. The batch runs one run per row and counts the failed one

```python tab="Python" tab-group="language"
# Row 3 is marked bad, so one run fails and the batch says so instead of reporting four clean rows.
batch = builder.workflows.start_batch("customer_check", sheet["id"], mode="live")
while (page := builder.raw.agents.batches_batch_page(batch["id"]))["finished"] + page["failed"] < 4:
    time.sleep(1)
assert (page["total"], page["finished"], page["failed"]) == (4, 3, 1)
assert page["rows"][0]["status"] == "failed" and page["rows"][0]["runId"]
```

```ts tab="TypeScript"
// Row 3 is marked bad, so one run fails and the batch says so instead of reporting four clean rows.
const batch: any = await builder.workflows.startBatch('customer_check', sheet.id, { mode: 'live' });
let page: any = await builder.raw.agents.batches_batch_page({ path: { batch_id: batch.id } });
while (page.finished + page.failed < 4) {
  await new Promise((r) => setTimeout(r, 1000));
  page = await builder.raw.agents.batches_batch_page({ path: { batch_id: batch.id } });
}
assert.deepEqual([page.total, page.finished, page.failed], [4, 3, 1]);
assert.ok(page.rows[0].status === 'failed' && page.rows[0].runId);
```

```bash tab="CLI"
# Row 3 is marked bad, so one run fails and the batch says so instead of reporting four clean rows.
opsai workflows --json batch-start customer_check --file-id "$SHEET" --live > /dev/null
until [ "$(opsai runs --json list --workflow customer_check | jq 'length')" = 4 ]; do sleep 1; done
sleep 3
opsai runs --json list --workflow customer_check --status failed | jq -e 'length == 1'
```

Expected: four runs, three finished and one failed.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Read a document as full text or proposed fields from the SDK and CLI (card: bugs-workflows) | not a step here | Python, TypeScript, CLI | No `documents` noun or `opsai` verb reads a file, and the page's stack does not start the documents service, so the console steps and the api script hold it | `sdk/python/src/ops_ai/_cli/common.py:57` |
| Share a form and build a workflow from a description from the CLI (card: bugs-workflows) | not a step here | CLI | `opsai workflows form` is planned and the builder is the skill's script, `scripts/wf_builder.py`, not an `opsai` command | `sdk/python/src/ops_ai/_cli/workflows.py:104` |
| Read a batch's counts from the CLI (card: bugs-workflows) | 3 | CLI | No `opsai` verb shows a batch page, so the CLI tab counts the runs instead | `sdk/python/src/ops_ai/_cli/workflows.py:68` |

## What proves it

> [!IMPORTANT]
> Each numbered check in ui.mjs fails when its part breaks; the first check of each file proves the setup the rest depend on. In the SDK and CLI tabs, step 2 fails when a dry run starts a run or miscounts the rows, and step 3 fails when the batch does not make one run per row or hides the failed row.

## Details

| | |
|---|---|
| Services the run starts | platform, agents and files services and the workflow worker; no real model is called |
| Replaces | the old `uc-568` page and its ui script (moved as it was); the api script in agents-service/scripts stays for the api layer. The old cli script, which ran the builder skill's script, is no longer reached once the page has CLI tabs; it stays in agents-service/scripts until the manager decides |
