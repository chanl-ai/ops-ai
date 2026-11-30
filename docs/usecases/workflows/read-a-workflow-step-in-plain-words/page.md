# Read a workflow step in plain words

Status: draft. In this example we will read what a refund workflow's last step receives from the steps before it, first with no run behind it and then with the values of a real run, with a customer's email masked, and have a viewer read the same sheet. It assumes a builder and a viewer in the same team, and a workflow that has run once.

| Use case | |
|---|---|
| Id | `uc-512` |
| Area | Workflows |
| Runs | api, Python, TypeScript; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-512` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A step lists each earlier step's fields with the last run's values, masked; a step added to the working copy lists its fields at once; a viewer reads the same | api | 1-4 | 2, 3 |
| S2 | A developer reads the same with the Python and TypeScript SDKs | sdk | 1-3 | 2 |
| S3 | A builder reads a step in plain words in the console, picks a field by name, and the next run reads the picked value; every state of the sheet reads in words and a viewer changes nothing | ui | 5 | 6, 9, 10 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the refund workflow | Builder | the `builder` profile |
| Ravi Menon, who may read it | Viewer | the `viewer` profile |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

builder = OpsAI(profile="builder")
viewer = OpsAI(profile="viewer")
REFUND = """
schemaVersion: 2
id: refund_check
name: Refund check
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Refund asked, parameters: {inputSchema: {type: object, properties: {amount: {type: number}, customer: {type: string}}}}}
- {id: fields, type: ops.data.set, typeVersion: 1, name: Fields, parameters: {values: {amount: "$.input.amount", contact: "$.input.customer"}}}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Done, parameters: {outcome: ok}}
connections:
- {from: {node: start, port: payload}, to: {node: fields, port: in}}
- {from: {node: fields, port: out}, to: {node: done, port: in}}
"""


def fields_of(person):
    got = person.raw.agents.workflows_definition_sample("refund_check", step="done")
    body = got if isinstance(got, dict) else got.model_dump(by_alias=True)
    return body, {f["name"]: f for s in body["steps"] if s["id"] == "fields" for f in s["fields"]}


builder.workflows.apply(REFUND)
builder.workflows.publish("refund_check", note="First release")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const builder = new OpsAI({ profile: 'builder' });
const viewer = new OpsAI({ profile: 'viewer' });
const node = (id: string, type: string, name: string, parameters: object = {}) => ({ id, type, typeVersion: 1, name, parameters });
const link = (from: string, port: string, to: string) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });
const refund = {
  schemaVersion: 2,
  id: 'refund_check',
  name: 'Refund check',
  nodes: [
    node('start', 'ops.trigger.request', 'Refund asked', { inputSchema: { type: 'object', properties: { amount: { type: 'number' }, customer: { type: 'string' } } } }),
    node('fields', 'ops.data.set', 'Fields', { values: { amount: '$.input.amount', contact: '$.input.customer' } }),
    node('done', 'ops.flow.end', 'Done', { outcome: 'ok' }),
  ],
  connections: [link('start', 'payload', 'fields'), link('fields', 'out', 'done')],
};

async function fieldsOf(person: OpsAI) {
  const body: any = await person.raw.agents.workflows_definition_sample({ path: { workflow_id: 'refund_check' }, query: { step: 'done' } });
  const sheet: any = (body.data ?? body).steps.find((s: any) => s.id === 'fields');
  return { body: body.data ?? body, fields: Object.fromEntries(sheet.fields.map((f: any) => [f.name, f])) };
}

await builder.workflows.apply(refund);
await builder.workflows.publish('refund_check', 'First release');
```

## Steps

### 1. Before any run the fields are listed with no values

```python tab="Python" tab-group="language"
# A new step can be wired by name before anything has run: the fields exist, the values do not yet.
body, fields = fields_of(builder)
assert body["run"] is None
assert {"amount", "contact"} <= set(fields)
```

```ts tab="TypeScript"
// A new step can be wired by name before anything has run: the fields exist, the values do not yet.
const before = await fieldsOf(builder);
assert.equal(before.body.run, null);
assert.ok('amount' in before.fields && 'contact' in before.fields);
```

Expected: the Fields step's `amount` and `contact`, and no run.

### 2. After a run each field shows the run's value, masked

```python tab="Python" tab-group="language"
# The values come from the team's last run, so the builder sees real data; a customer's email is masked on the way.
started = builder.runs.start("refund_check", input={"amount": 42, "customer": "alex.moreau@harborpine.example"}, mode="live")
builder.runs.wait(started["runId"])
body, fields = fields_of(builder)
assert body["run"]["id"] == started["runId"]
assert fields["amount"]["sample"] == "42"
assert "alex.moreau" not in str(fields["contact"]["sample"])
```

```ts tab="TypeScript"
// The values come from the team's last run, so the builder sees real data; a customer's email is masked on the way.
const started = await builder.runs.start('refund_check', { input: { amount: 42, customer: 'alex.moreau@harborpine.example' }, mode: 'live' });
await builder.runs.wait(started.runId);
const after = await fieldsOf(builder);
assert.equal(after.body.run.id, started.runId);
assert.equal(after.fields.amount.sample, '42');
assert.ok(!String(after.fields.contact.sample).includes('alex.moreau'));
```

Expected: `amount` reads 42 and the email shows masked.

### 3. A viewer reads the same sheet

```python tab="Python" tab-group="language"
# Reading is allowed to a viewer, so a reviewer can see what a step receives without being able to change it.
_, seen = fields_of(viewer)
assert seen["amount"]["sample"] == "42"
```

```ts tab="TypeScript"
// Reading is allowed to a viewer, so a reviewer can see what a step receives without being able to change it.
const seen = await fieldsOf(viewer);
assert.equal(seen.fields.amount.sample, '42');
```

Expected: the same values.

## In the console

The ui layer is `ui.mjs`, checks 6 to 22: Done reads in plain words with the run's values and the email masked; the
field picker says Nothing matches for a miss and puts Fields → Amount as a chip; the picked path is saved, published and
read by the next run; every state of the sheet (loading, a failing sample with Retry, no run yet, first step, a step
type not installed, Fix on a problem, a value from a step that is gone) says what it is in words; and a viewer sees no
Delete and no picker. The command line has no way to read this sheet yet, so there is no CLI tab.

## Gaps

This page does not pass while a row here is open. Each row is a product change with its card to file.

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Read a step's sample from the command line (card: bugs-agents) | 1-3 | CLI | No `opsai` command reads what a step receives, so there is no CLI tab | `sdk/python/src/ops_ai/_cli/workflows.py:44` |
| A named SDK call for a step's sample (card: bugs-agents) | 1-3 | Python, TypeScript | The tabs call the generated `workflows_definition_sample` through `raw` | `sdk/python/src/ops_ai/_workflows.py` |

## What proves it

> [!IMPORTANT]
> Step 2 fails if the sample stops carrying the run's values or stops masking the customer's email: `amount` reads
> nothing or the email shows whole. Step 1 alone could pass on a sample that never reads a run.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no model is called |
| Replaces | the four old `uc-512` files: its page, api, sdk and ui scripts |
