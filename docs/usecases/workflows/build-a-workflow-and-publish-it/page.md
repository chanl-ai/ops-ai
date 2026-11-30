# Build a workflow and publish it

Status: draft. In this example we will build a refund workflow for an online store, have its check name a wiring mistake, save it as a draft that no live run can use, publish it, and watch a live run end with the refund amount. It assumes a builder in a team that publishes without a review; the console steps use a team where a second person reviews.

| Use case | |
|---|---|
| Id | `uc-092` |
| Area | Workflows |
| Runs | api, Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-092` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder is told of a wiring mistake, saves a draft that no live run can use, publishes it and a live run ends with its output; pausing it refuses live starts until it is resumed | api | 1-4 | 3, 4 |
| S2 | A developer does steps 1 to 3 with the Python and TypeScript SDKs | sdk | 1-3 | 3 |
| S3 | A developer does steps 1 to 3 from a file with `opsai` | cli | 1-3 | 3 |
| S4 | A builder makes the workflow in the console, edits every built step type in its generated form, asks for a review, cannot approve their own request, and a second person's approval takes it live; a live run shows its output, pause and resume stop and allow live starts, and a queued run is cancelled from its page | ui | 5 | 5 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the workflow | Builder | the `builder` profile |
| Maya Okafor, who reviews a publish in the console steps | Approver | the `approver` profile |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import Conflict
import pytest

ops = OpsAI(profile="builder")
REFUND = """
schemaVersion: 2
id: refund_an_order
name: Refund an order
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Refund asked}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Refunded, parameters: {outcome: refunded, output: "$.input.amount"}}
connections:
- {from: {node: start, port: payload}, to: {node: done, port: in}}
"""
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = new OpsAI({ profile: 'builder' });
const end = { id: 'done', type: 'ops.flow.end', typeVersion: 1, name: 'Refunded', parameters: { outcome: 'refunded', output: '$.input.amount' } };
const refund = {
  schemaVersion: 2,
  id: 'refund_an_order',
  name: 'Refund an order',
  nodes: [{ id: 'start', type: 'ops.trigger.request', typeVersion: 1, name: 'Refund asked' }, end],
  connections: [{ from: { node: 'start', port: 'payload' }, to: { node: 'done', port: 'in' } }],
};
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
cat > refund.yaml <<'YAML'
schemaVersion: 2
id: refund_an_order
name: Refund an order
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Refund asked}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Refunded, parameters: {outcome: refunded, output: "$.input.amount"}}
connections:
- {from: {node: start, port: payload}, to: {node: done, port: in}}
YAML
sed 's/node: done, port: in/node: ghost, port: in/' refund.yaml > broken.yaml
echo '{"amount": 42}' > amount.json
```

## Steps

### 1. The check names a wiring mistake

```python tab="Python" tab-group="language"
# The check says what is wrong in words before anyone saves a workflow that could never finish.
broken = REFUND.replace("node: done, port: in", "node: ghost, port: in")
check = ops.workflows.validate(broken)
assert not check.ok
assert any(c["code"] == "unknown_node" for c in check.errors)
```

```ts tab="TypeScript"
// The check says what is wrong in words before anyone saves a workflow that could never finish.
const broken = { ...refund, connections: [{ from: { node: 'start', port: 'payload' }, to: { node: 'ghost', port: 'in' } }] };
const check = await ops.workflows.validate(broken);
assert.equal(check.ok, false);
assert.ok(check.errors.some((c: any) => c.code === 'unknown_node'));
```

```bash tab="CLI"
# The check says what is wrong in words before anyone saves a workflow that could never finish.
broken_check=$(opsai workflows --json validate broken.yaml || true)
jq -e '.ok == false and any(.checks[]; .code == "unknown_node")' <<<"$broken_check"
```

Expected: not ok, with a check that a connection ends at a step that is not in the workflow.

### 2. A draft starts no live run

```python tab="Python" tab-group="language"
# A draft is for trying; only a published version may touch real systems.
ops.workflows.apply(REFUND)
with pytest.raises(Conflict) as early:
    ops.runs.start("refund_an_order", input={"amount": 42}, mode="live")
assert early.value.code == "not_live"
```

```ts tab="TypeScript"
// A draft is for trying; only a published version may touch real systems.
await ops.workflows.apply(refund);
await assert.rejects(ops.runs.start('refund_an_order', { input: { amount: 42 }, mode: 'live' }), { code: 'not_live' });
```

```bash tab="CLI"
# A draft is for trying; only a published version may touch real systems.
opsai workflows --json apply refund.yaml | jq -e '.workflowId == "refund_an_order"'
if early=$(opsai workflows run refund_an_order --input amount.json --live 2>&1); then exit 1; fi
grep -q '^not_live:' <<<"$early"
```

Expected: refused with `not_live`.

### 3. Publish it and a live run ends with its output

```python tab="Python" tab-group="language"
# The paired half of step 2: the same start is accepted once a version is live, and the run's result is the amount.
ops.workflows.publish("refund_an_order", note="First release")
started = ops.runs.start("refund_an_order", input={"amount": 42}, mode="live")
run = ops.runs.wait(started["runId"])
assert (run["status"], run["outcome"], run["output"]) == ("succeeded", "refunded", 42)
```

```ts tab="TypeScript"
// The paired half of step 2: the same start is accepted once a version is live, and the run's result is the amount.
await ops.workflows.publish('refund_an_order', 'First release');
const started = await ops.runs.start('refund_an_order', { input: { amount: 42 }, mode: 'live' });
const run = await ops.runs.wait(started.runId);
assert.deepEqual([run.status, run.outcome, run.output], ['succeeded', 'refunded', 42]);
```

```bash tab="CLI"
# The paired half of step 2: the same start is accepted once a version is live, and the run's result is the amount.
opsai workflows --json publish refund_an_order --note "First release" | jq -e '.status == "approved"'
opsai workflows --json run refund_an_order --input amount.json --live --wait \
  | jq -e '.status == "succeeded" and .outcome == "refunded" and .output == 42'
```

Expected: succeeded, outcome `refunded`, output 42.

## In the console

The api layer also pauses the live workflow: a live start is refused with `workflow_paused`, and resuming lets the
same start through (check 4). The Python SDK can resume a workflow; the TypeScript SDK and the command line cannot yet,
so pause and resume stay in `api.py` and the console.

The ui layer is `ui.mjs`, checks 1 to 10. It makes the workflow from New workflow, edits every built step type in its
generated form, edits the End step, saves it in the working copy and checks that a live run of it is refused. James asks
for a review; the workflow shows In review and James cannot approve his own request. Maya approves; version 2 is live
and a live run shows 42 as its result on the run page. Pause then refuses live starts and resume allows them, and a
queued run is cancelled from its page and no worker runs a step of it.

## Gaps

This page does not pass while a row here is open. Each row is a product change with its card to file.

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Resume a paused workflow from the TypeScript SDK and the command line (card: bugs-agents) | not a step yet | TypeScript, CLI | `workflows.resume` and `opsai workflows resume` do not exist; Python has `resume` | `sdk/typescript/src/workflows.ts:162`, `sdk/python/src/ops_ai/_cli/workflows.py:76` |

## What proves it

> [!IMPORTANT]
> Step 3 fails if a published version stops being startable live: the paired start in step 2 is refused, so step 2
> cannot pass for a workflow that refuses every live run. Step 5 fails if the requester can approve their own publish
> request. The worker's queue, its lease and what happens when it is killed are the engine's own tests.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no model is called |
| Replaces | `uc-092`'s sdk and ui scripts and its flat page |
