# Read a run on its canvas

Status: draft. In this example, a builder at a bank opens a finished run on its workflow's own canvas, read-only, and sees each step marked passed, failed or skipped, with its input and error one click away. A developer reads the same marks from a run's steps. It assumes a signed-in builder; the console steps use the demo's customer summary workflow, the SDK and CLI steps make their own.

| Use case | |
|---|---|
| Id | `uc-115` |
| Area | Workflows |
| Runs | Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-115` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A person opens a run and finds each step marked passed, failed or skipped, opens the failed step for its input and error, and sees a workflow with no saved positions laid out | ui | 1-5 | 1, 2, 3, 4, 5 |
| S2 | A developer reads which steps a run took, which it skipped and why a run failed | sdk, cli | 1-3 | 2, 3 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the workflows and reads the runs | Builder | the `builder` profile |

## Before you start

The ui layer starts the demo stack with a workflow worker and the scripted model and signs in on the login page. The Python, TypeScript and CLI steps sign in as the builder profile on the stack the page starts and make their own workflow. No real model is called.

```python tab="Python" tab-group="language"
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
```

## Steps

### 1. The workflow is live

```python tab="Python" tab-group="language"
# A run draws on the version that was live when it started, so the canvas has something to mark.
builder.workflows.apply(CHECK)
builder.workflows.publish("customer_check")
nodes = [n["id"] for n in builder.workflows.get_definition("customer_check")["definition"]["nodes"]]
assert nodes == ["start", "gate", "checked", "rejected"]
```

```ts tab="TypeScript"
// A run draws on the version that was live when it started, so the canvas has something to mark.
await builder.workflows.apply(CHECK);
await builder.workflows.publish('customer_check');
const stored: any = await builder.workflows.getDefinition('customer_check');
const nodes: string[] = stored.definition.nodes.map((n: any) => n.id);
assert.deepEqual(nodes, ['start', 'gate', 'checked', 'rejected']);
```

```bash tab="CLI"
# A run draws on the version that was live when it started, so the canvas has something to mark.
opsai workflows --json apply customer-check.yaml > /dev/null
opsai workflows --json publish customer_check > /dev/null
opsai workflows export customer_check --format json | jq -e '[.nodes[].id] == ["start", "gate", "checked", "rejected"]'
```

### 2. A passing run took one end and skipped the other

```python tab="Python" tab-group="language"
# A step with no row in the run is the one the canvas draws as skipped, so the path not taken is never shown as done.
run = builder.workflows.run("customer_check", input={"customerId": "CUS-5001", "status": "ok"}, mode="live", wait=True)
taken = {s["nodeId"]: s["status"] for s in builder.runs.get(run["id"])["steps"]}
assert [n for n in nodes if n not in taken] == ["rejected"] and set(taken) == {"start", "gate", "checked"}
```

```ts tab="TypeScript"
// A step with no row in the run is the one the canvas draws as skipped, so the path not taken is never shown as done.
const run = await builder.workflows.run('customer_check', { input: { customerId: 'CUS-5001', status: 'ok' }, mode: 'live', wait: true });
const seen: any = await builder.runs.get(run.id);
const taken = seen.steps.map((s: any) => s.nodeId);
assert.deepEqual(nodes.filter((n) => !taken.includes(n)), ['rejected']);
```

```bash tab="CLI"
# A step with no row in the run is the one the canvas draws as skipped, so the path not taken is never shown as done.
RUN=$(opsai workflows --json run customer_check --input '{"customerId": "CUS-5001", "status": "ok"}' --live --wait | jq -r .id)
opsai workflows --json inspect "$RUN" | jq -e '[.steps[].nodeId] | sort == ["checked", "gate", "start"]'
```

### 3. A failing run says where it ended

```python tab="Python" tab-group="language"
# The bad customer ends on the Rejected step, which a person finds first on the canvas instead of reading the step table.
bad = builder.workflows.run("customer_check", input={"customerId": "CUS-5003", "status": "bad"}, mode="live", wait=True)
failed = builder.runs.get(bad["id"])
assert failed["status"] == "failed" and failed["outcome"] == "rejected" and {s["nodeId"] for s in failed["steps"]} == {"start", "gate", "rejected"}
```

```ts tab="TypeScript"
// The bad customer ends on the Rejected step, which a person finds first on the canvas instead of reading the step table.
const bad = await builder.workflows.run('customer_check', { input: { customerId: 'CUS-5003', status: 'bad' }, mode: 'live', wait: true });
const failed: any = await builder.runs.get(bad.id);
assert.deepEqual([failed.status, failed.outcome], ['failed', 'rejected']);
assert.deepEqual(failed.steps.map((s: any) => s.nodeId).sort(), ['gate', 'rejected', 'start']);
```

```bash tab="CLI"
# The bad customer ends on the Rejected step, which a person finds first on the canvas instead of reading the step table.
BAD=$(opsai workflows --json run customer_check --input '{"customerId": "CUS-5003", "status": "bad"}' --live --wait | jq -r .id)
opsai workflows --json inspect "$BAD" | jq -e '.status == "failed" and .outcome == "rejected" and ([.steps[].nodeId] | sort == ["gate", "rejected", "start"])'
```

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Read a run's marks as passed, failed or skipped from the SDK and CLI (card: bugs-workflows) | 2-3 | Python, TypeScript, CLI | No call returns the canvas's marks; the tabs read the run's steps and treat a node with no step as skipped | `sdk/python/src/ops_ai/_workflows.py:91` |

## What proves it

> [!IMPORTANT]
> Console checks 1 and 2 fail when a run marks a step it did not take as passed or hides the failed step. In the SDK and CLI tabs, step 2 fails when the run holds a row for the end it did not reach, and step 3 fails when a bad customer does not end failed on Rejected.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no real model is called |
| Replaces | the old `uc-115` page and ui script (moved as it was) |
