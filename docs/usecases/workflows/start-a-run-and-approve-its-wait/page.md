# Start a run and approve its wait

Status: draft. In this example we will start runs of an invoice approval workflow for a software company, watch one stop at a person's approval, approve it from another account, and watch it finish. It assumes a builder, an approver and a viewer in the same team, and a workflow with an If on the amount and a Human review.

| Use case | |
|---|---|
| Id | `uc-008` |
| Area | Workflows |
| Runs | api, Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-008` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A run over the limit stops at an approval, a run under it finishes at once, and the approver's decision finishes the first | api | 1-5 | 4 |
| S2 | A developer does the same with the Python and TypeScript SDKs | sdk | 1-5 | 4 |
| S3 | A developer does the same from a file with `opsai` | cli | 1-5 | 4 |
| S4 | A builder starts the run in the console, sees it wait, the approver approves it in Human Tasks, and the run page says it succeeded | ui | 6 | 6 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds and starts the runs | Builder | the `builder` profile |
| Maya Okafor, who approves invoices over the limit | Approver | the `approver` profile |
| Ravi Menon, who may read the runs | Viewer | the `viewer` profile |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import Forbidden
import pytest

builder = OpsAI(profile="builder")
approver = OpsAI(profile="approver")
viewer = OpsAI(profile="viewer")
INVOICE = """
schemaVersion: 2
id: invoice_approval
name: Invoice approval
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Invoice received}
- {id: big, type: ops.flow.if, typeVersion: 1, name: Over the limit, parameters: {conditions: [{left: "$.input.amount", op: gt, right: 1000}]}}
- {id: review, type: ops.flow.humanReview, typeVersion: 1, name: Finance manager decides, parameters: {title: Approve an invoice over the limit, summary: "$.input.invoiceId"}}
- {id: approved, type: ops.flow.end, typeVersion: 1, name: Approved, parameters: {outcome: approved}}
- {id: rejected, type: ops.flow.end, typeVersion: 1, name: Rejected, parameters: {outcome: rejected}}
- {id: small, type: ops.flow.end, typeVersion: 1, name: Under the limit, parameters: {outcome: auto_approved}}
connections:
- {from: {node: start, port: payload}, to: {node: big, port: in}}
- {from: {node: big, port: "true"}, to: {node: review, port: in}}
- {from: {node: big, port: "false"}, to: {node: small, port: in}}
- {from: {node: review, port: approve}, to: {node: approved, port: in}}
- {from: {node: review, port: reject}, to: {node: rejected, port: in}}
"""
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const builder = new OpsAI({ profile: 'builder' });
const approver = new OpsAI({ profile: 'approver' });
const viewer = new OpsAI({ profile: 'viewer' });
const node = (id: string, type: string, name: string, parameters: object = {}) => ({ id, type, typeVersion: 1, name, parameters });
const link = (from: string, port: string, to: string) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });
const invoice = {
  schemaVersion: 2,
  id: 'invoice_approval',
  name: 'Invoice approval',
  nodes: [
    node('start', 'ops.trigger.request', 'Invoice received'),
    node('big', 'ops.flow.if', 'Over the limit', { conditions: [{ left: '$.input.amount', op: 'gt', right: 1000 }] }),
    node('review', 'ops.flow.humanReview', 'Finance manager decides', { title: 'Approve an invoice over the limit', summary: '$.input.invoiceId' }),
    node('approved', 'ops.flow.end', 'Approved', { outcome: 'approved' }),
    node('rejected', 'ops.flow.end', 'Rejected', { outcome: 'rejected' }),
    node('small', 'ops.flow.end', 'Under the limit', { outcome: 'auto_approved' }),
  ],
  connections: [
    link('start', 'payload', 'big'), link('big', 'true', 'review'), link('big', 'false', 'small'),
    link('review', 'approve', 'approved'), link('review', 'reject', 'rejected'),
  ],
};
```

```bash tab="CLI"
set -euo pipefail
cat > invoice-approval.yaml <<'YAML'
schemaVersion: 2
id: invoice_approval
name: Invoice approval
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Invoice received}
- {id: big, type: ops.flow.if, typeVersion: 1, name: Over the limit, parameters: {conditions: [{left: "$.input.amount", op: gt, right: 1000}]}}
- {id: review, type: ops.flow.humanReview, typeVersion: 1, name: Finance manager decides, parameters: {title: Approve an invoice over the limit, summary: "$.input.invoiceId"}}
- {id: approved, type: ops.flow.end, typeVersion: 1, name: Approved, parameters: {outcome: approved}}
- {id: rejected, type: ops.flow.end, typeVersion: 1, name: Rejected, parameters: {outcome: rejected}}
- {id: small, type: ops.flow.end, typeVersion: 1, name: Under the limit, parameters: {outcome: auto_approved}}
connections:
- {from: {node: start, port: payload}, to: {node: big, port: in}}
- {from: {node: big, port: "true"}, to: {node: review, port: in}}
- {from: {node: big, port: "false"}, to: {node: small, port: in}}
- {from: {node: review, port: approve}, to: {node: approved, port: in}}
- {from: {node: review, port: reject}, to: {node: rejected, port: in}}
YAML
echo '{"invoiceId": "INV-2", "amount": 1500}' > big.json
echo '{"invoiceId": "INV-1", "amount": 400}' > small.json
```

## Steps

### 1. Publish the workflow

```python tab="Python" tab-group="language"
# A run in live mode starts only from a published version, so the builder publishes first.
builder.workflows.apply(INVOICE)
published = builder.workflows.publish("invoice_approval", note="First release")
assert published["status"] == "approved"
```

```ts tab="TypeScript"
// A run in live mode starts only from a published version, so the builder publishes first.
await builder.workflows.apply(invoice);
const published = await builder.workflows.publish('invoice_approval', 'First release');
assert.equal(published.status, 'approved');
```

```bash tab="CLI"
# A run in live mode starts only from a published version, so the builder publishes first.
opsai workflows --json apply invoice-approval.yaml | jq -e '.workflowId == "invoice_approval"'
opsai workflows --json publish invoice_approval --note "First release" | jq -e '.status == "approved"'
```

Expected: the workflow is live as its first version.

### 2. A run over the limit waits for a person

```python tab="Python" tab-group="language"
# The wait is the point of the workflow: nothing is approved until a person decides.
started = builder.runs.start("invoice_approval", input={"invoiceId": "INV-2", "amount": 1500}, mode="live")
waiting = builder.runs.wait(started["runId"])
assert waiting["status"] == "waiting" and waiting["taskId"]
```

```ts tab="TypeScript"
// The wait is the point of the workflow: nothing is approved until a person decides.
const started = await builder.runs.start('invoice_approval', { input: { invoiceId: 'INV-2', amount: 1500 }, mode: 'live' });
const waiting = await builder.runs.wait(started.runId);
assert.equal(waiting.status, 'waiting');
assert.ok(waiting.taskId);
```

```bash tab="CLI"
# The wait is the point of the workflow: nothing is approved until a person decides.
RUN=$(opsai workflows --json run invoice_approval --input big.json --live --wait)
echo "$RUN" | jq -e '.status == "waiting" and (.taskId | length > 0)'
TASK=$(echo "$RUN" | jq -r .taskId)
RUN_ID=$(echo "$RUN" | jq -r .id)
```

Expected: the run is waiting, and its task is the one the approver will find.

### 3. A run under the limit finishes without a task

```python tab="Python" tab-group="language"
# Paired with step 2: the same workflow does not stop a small invoice, so the stop comes from the amount.
small = builder.runs.start("invoice_approval", input={"invoiceId": "INV-1", "amount": 400}, mode="live")
done = builder.runs.wait(small["runId"])
assert (done["status"], done["outcome"]) == ("succeeded", "auto_approved")
```

```ts tab="TypeScript"
// Paired with step 2: the same workflow does not stop a small invoice, so the stop comes from the amount.
const small = await builder.runs.start('invoice_approval', { input: { invoiceId: 'INV-1', amount: 400 }, mode: 'live' });
const done = await builder.runs.wait(small.runId);
assert.deepEqual([done.status, done.outcome], ['succeeded', 'auto_approved']);
```

```bash tab="CLI"
# Paired with step 2: the same workflow does not stop a small invoice, so the stop comes from the amount.
opsai workflows --json run invoice_approval --input small.json --live --wait \
  | jq -e '.status == "succeeded" and .outcome == "auto_approved"'
```

Expected: succeeded with the outcome `auto_approved`.

### 4. The approver approves and the run finishes

```python tab="Python" tab-group="language"
# The approver signs in as themselves; the decision, not the builder, finishes the run.
approver.tasks.decide(waiting["taskId"], "approve", reason="Inside the quarter's budget.")
finished = builder.runs.wait(started["runId"])
assert (finished["status"], finished["outcome"]) == ("succeeded", "declined")
```

```ts tab="TypeScript"
// The approver signs in as themselves; the decision, not the builder, finishes the run.
await approver.tasks.decide(waiting.taskId, 'approve', { reason: "Inside the quarter's budget." });
const finished = await builder.runs.wait(started.runId);
assert.deepEqual([finished.status, finished.outcome], ['succeeded', 'declined']);
```

```bash tab="CLI"
# The approver signs in as themselves; the decision, not the builder, finishes the run.
opsai tasks decide "$TASK" approve --reason "Inside the quarter's budget." --profile approver --json > /dev/null
opsai runs list --json | jq -e --arg id "$RUN_ID" 'any(.[]; .id == $id and .status == "succeeded" and .outcome == "declined")'
```

Expected: the run finished with the outcome `approved`.

### 5. A viewer cannot decide

```python tab="Python" tab-group="language"
# A second run waits for the viewer, who may read it but not decide; the decision is refused, not ignored.
second = builder.runs.start("invoice_approval", input={"invoiceId": "INV-3", "amount": 2200}, mode="live")
open_task = builder.runs.wait(second["runId"])["taskId"]
with pytest.raises(Forbidden):
    viewer.tasks.decide(open_task, "approve")
assert builder.runs.wait(second["runId"])["status"] == "waiting"
```

```ts tab="TypeScript"
// A second run waits for the viewer, who may read it but not decide; the decision is refused, not ignored.
const second = await builder.runs.start('invoice_approval', { input: { invoiceId: 'INV-3', amount: 2200 }, mode: 'live' });
const openTask = (await builder.runs.wait(second.runId)).taskId!;
await assert.rejects(viewer.tasks.decide(openTask, 'approve'), { status: 403 });
assert.equal((await builder.runs.wait(second.runId)).status, 'waiting');
```

```bash tab="CLI"
# A second run waits for the viewer, who may read it but not decide; the decision is refused, not ignored.
echo '{"invoiceId": "INV-3", "amount": 2200}' > third.json
OPEN=$(opsai workflows --json run invoice_approval --input third.json --live --wait | jq -r .taskId)
if refused=$(opsai tasks decide "$OPEN" approve --profile viewer 2>&1); then exit 1; fi
grep -q '^role_required:' <<<"$refused"
```

Expected: refused, and the run is still waiting.

## Gaps

None open.

## What proves it

> [!IMPORTANT]
> Step 4 fails if the approver's decision stops finishing the run: the run stays `waiting` and the outcome is never
> `approved`. Step 2 fails if the run no longer stops for a person, and step 3 fails if the If stops letting a small
> invoice through. The queue that moves the run on, the lease a worker takes and a killed worker's retry are the engine's
> own tests (`services/agents-service/tests`), not this page.

## In the console

The ui layer is step 6 in `ui.mjs`: James starts the run from the workflow's page, the run page says it is waiting for
a person, Maya approves it in Human Tasks, and the run page says it succeeded.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no model is called |
| Replaces | the old `uc-008` page and script, which checked the same run through the v1 thread routes |
