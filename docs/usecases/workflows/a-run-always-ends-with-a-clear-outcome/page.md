# A run always ends with a clear outcome

Status: draft. In this example, a builder at a bank's operations desk sees that every workflow run ends with a clear outcome. A run nothing is working on shows Stuck with the reason and a Retry, and an email whose run will not start is set aside with Run again. It assumes a builder, the stack's worker and the mail intake of the sample team.

| Use case | |
|---|---|
| Id | `uc-567` |
| Area | Workflows |
| Runs | Python, TypeScript, CLI; console steps in `ui.mjs`; the api script is still in agents-service/scripts |
| Run it | `make usecase-test UC=uc-567` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A finished run says its outcome, a run waiting on a person says so until it is cancelled, and Retry is refused on a run that is not Stuck | sdk, cli | 1-3 | 3 |
| S2 | A run nothing is working on shows Stuck with its reason and a Retry; an email whose run will not start is set aside with Run again | ui, api | ui.mjs, api checks 11 to 15 | see the scripts |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds and starts the workflows | Builder | the `builder` profile |

## Before you start

The Python, TypeScript and CLI steps sign in as the builder profile on the stack `make up` started, and the stack's worker runs their workflows. The ui layer starts its own stack on the scripted model. No real model is called.

```python tab="Python" tab-group="language"
import pytest
from ops_ai import OpsAI
from ops_ai.errors import Conflict

builder = OpsAI(profile="builder")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const builder = new OpsAI({ profile: 'builder' });
const node = (id: string, type: string, name: string, parameters: object = {}) => ({ id, type, typeVersion: 1, name, parameters });
const link = (from: string, port: string, to: string) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
```

## Steps

### 1. A finished run says its outcome

```python tab="Python" tab-group="language"
# The End step names the outcome, so a person reads cleared on the run instead of working it out from the steps.
builder.workflows.apply("""
schemaVersion: 2
id: account_hold_check
name: Account hold check
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Hold requested}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Cleared, parameters: {outcome: cleared}}
connections:
- {from: {node: start, port: payload}, to: {node: done, port: in}}
""")
builder.workflows.publish("account_hold_check")
run = builder.workflows.run("account_hold_check", input={"customer": "Dana Whitfield"}, mode="live", wait=True)
assert (run["status"], run["outcome"]) == ("succeeded", "cleared")
```

```ts tab="TypeScript"
// The End step names the outcome, so a person reads cleared on the run instead of working it out from the steps.
await builder.workflows.apply({
  schemaVersion: 2,
  id: 'account_hold_check',
  name: 'Account hold check',
  nodes: [node('start', 'ops.trigger.request', 'Hold requested'), node('done', 'ops.flow.end', 'Cleared', { outcome: 'cleared' })],
  connections: [link('start', 'payload', 'done')],
});
await builder.workflows.publish('account_hold_check');
const run = await builder.workflows.run('account_hold_check', { input: { customer: 'Dana Whitfield' }, mode: 'live', wait: true });
assert.deepEqual([run.status, run.outcome], ['succeeded', 'cleared']);
```

```bash tab="CLI"
# The End step names the outcome, so a person reads cleared on the run instead of working it out from the steps.
cat > account-hold-check.yaml <<'YAML'
schemaVersion: 2
id: account_hold_check
name: Account hold check
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Hold requested}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Cleared, parameters: {outcome: cleared}}
connections:
- {from: {node: start, port: payload}, to: {node: done, port: in}}
YAML
opsai workflows --json apply account-hold-check.yaml > /dev/null
opsai workflows --json publish account_hold_check > /dev/null
echo '{"customer": "Dana Whitfield"}' > hold.json
opsai workflows --json run account_hold_check --input hold.json --live --wait | jq -e '.status == "succeeded" and .outcome == "cleared"'
```

Expected: the run succeeded with the outcome `cleared`.

### 2. A run waiting on a person says so, and Cancel ends it

```python tab="Python" tab-group="language"
# A run that waits is never shown as running; it names the task it waits on, and Cancel gives it its last state.
builder.workflows.apply("""
schemaVersion: 2
id: account_hold_review
name: Account hold review
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Hold requested}
- {id: review, type: ops.flow.humanReview, typeVersion: 1, name: Compliance decides, parameters: {title: Release the hold on this account}}
- {id: released, type: ops.flow.end, typeVersion: 1, name: Released, parameters: {outcome: released}}
- {id: kept, type: ops.flow.end, typeVersion: 1, name: Kept, parameters: {outcome: kept}}
connections:
- {from: {node: start, port: payload}, to: {node: review, port: in}}
- {from: {node: review, port: approve}, to: {node: released, port: in}}
- {from: {node: review, port: reject}, to: {node: kept, port: in}}
""")
builder.workflows.publish("account_hold_review")
waiting = builder.workflows.run("account_hold_review", input={"customer": "Dana Whitfield"}, mode="live", wait=True)
assert waiting["status"] == "waiting" and waiting["taskId"]
builder.runs.cancel(waiting["id"])
assert builder.runs.get(waiting["id"])["status"] == "cancelled"
```

```ts tab="TypeScript"
// A run that waits is never shown as running; it names the task it waits on, and Cancel gives it its last state.
await builder.workflows.apply({
  schemaVersion: 2,
  id: 'account_hold_review',
  name: 'Account hold review',
  nodes: [
    node('start', 'ops.trigger.request', 'Hold requested'),
    node('review', 'ops.flow.humanReview', 'Compliance decides', { title: 'Release the hold on this account' }),
    node('released', 'ops.flow.end', 'Released', { outcome: 'released' }),
    node('kept', 'ops.flow.end', 'Kept', { outcome: 'kept' }),
  ],
  connections: [link('start', 'payload', 'review'), link('review', 'approve', 'released'), link('review', 'reject', 'kept')],
});
await builder.workflows.publish('account_hold_review');
const waiting: any = await builder.workflows.run('account_hold_review', { input: { customer: 'Dana Whitfield' }, mode: 'live', wait: true });
assert.ok(waiting.status === 'waiting' && waiting.taskId);
await builder.runs.cancel(waiting.id);
assert.equal(((await builder.runs.get(waiting.id)) as any).status, 'cancelled');
```

```bash tab="CLI"
# A run that waits is never shown as running; it names the task it waits on, and Cancel gives it its last state.
cat > account-hold-review.yaml <<'YAML'
schemaVersion: 2
id: account_hold_review
name: Account hold review
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Hold requested}
- {id: review, type: ops.flow.humanReview, typeVersion: 1, name: Compliance decides, parameters: {title: Release the hold on this account}}
- {id: released, type: ops.flow.end, typeVersion: 1, name: Released, parameters: {outcome: released}}
- {id: kept, type: ops.flow.end, typeVersion: 1, name: Kept, parameters: {outcome: kept}}
connections:
- {from: {node: start, port: payload}, to: {node: review, port: in}}
- {from: {node: review, port: approve}, to: {node: released, port: in}}
- {from: {node: review, port: reject}, to: {node: kept, port: in}}
YAML
opsai workflows --json apply account-hold-review.yaml > /dev/null
opsai workflows --json publish account_hold_review > /dev/null
WAITING=$(opsai workflows --json run account_hold_review --input hold.json --live --wait)
echo "$WAITING" | jq -e '.status == "waiting" and (.taskId | length > 0)'
HELD=$(echo "$WAITING" | jq -r .id)
opsai runs cancel "$HELD" > /dev/null
opsai runs show "$HELD" --json | jq -e '.status == "cancelled"'
```

Expected: the run read `waiting` with a task, then `cancelled` after Cancel.

### 3. Retry is for a Stuck run only

```python tab="Python" tab-group="language"
# Retry carries a Stuck run on without sending anything twice, so a run that is not Stuck must be refused it.
with pytest.raises(Conflict) as refused:
    builder.runs.retry(waiting["id"])
assert refused.value.code == "run_not_stuck"
assert builder.runs.get(waiting["id"])["status"] == "cancelled"
```

```ts tab="TypeScript"
// Retry carries a Stuck run on without sending anything twice, so a run that is not Stuck must be refused it.
await assert.rejects(builder.runs.retry(waiting.id), (e: any) => e.status === 409 && e.code === 'run_not_stuck');
assert.equal(((await builder.runs.get(waiting.id)) as any).status, 'cancelled');
```

```bash tab="CLI"
# Retry carries a Stuck run on without sending anything twice, so a run that is not Stuck must be refused it.
if refused=$(opsai runs retry "$HELD" 2>&1); then exit 1; fi
grep -q run_not_stuck <<<"$refused"
opsai runs show "$HELD" --json | jq -e '.status == "cancelled"'
```

Expected: Retry on the cancelled run is refused and the run stays `cancelled`. A Stuck run, which needs a worker that keeps dying, is made in the ui script and in api checks 11 to 15.

## Gaps

None open.

## What proves it

> [!IMPORTANT]
> Step 2 fails when a run waiting on a person is not read as waiting or Cancel does not end it as cancelled. Step 3 fails when Retry is accepted on a run that is not Stuck. The numbered checks in ui.mjs and in the api script in agents-service/scripts hold the Stuck run, Retry and the set-aside email.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no real model is called. The api script starts its own workers, a bank fake and a mail server |
| Replaces | the old uc-567 scripts (moved as they were). uc-141 check 1 is folded in as ui check 6c and uc-763 was deleted; uc-115, uc-123, uc-508 and uc-477 stay with their areas (see `workflows-use-cases.md`). |
