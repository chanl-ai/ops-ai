# Hold an agent's write for approval inside a workflow

Status: current.

In this example we will build a workflow with one agent step, whose agent freezes a disputed bank account. The write needs a person's approval, so we run the workflow, see the held write waiting for the reviewer, see the person who started the run refused when they try to approve it themselves, and let the reviewer approve it so the run finishes with the account frozen. A second run shows the other way out: the reviewer rejects the write, and the run stops with the reason. It assumes a signed-in builder, a signed-in reviewer in the same team, and a published agent named Account desk that holds the bank's freeze write.

| Use case | |
|---|---|
| Id | `uc-966` |
| Area | Workflows |
| Runs | API script, Python, TypeScript, CLI; console steps in their own script |
| Run it | `make usecase-test UC=uc-966` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A run whose agent step wants a write waits, and the write shows waiting for the reviewer | api | 2 | 2 |
| S2 | The person who started the run cannot approve its write | api | 3 | 3 |
| S3 | The reviewer approves and the run finishes with the write applied once | api | 4 | 4 |
| S4 | A rejected write stops the run with the reviewer's reason | api | 5 | 5 |
| S5 | A run whose agent step wants a write waits, and the write shows waiting for the reviewer | sdk | 2 | 2 |
| S6 | The person who started the run cannot approve its write | sdk | 3 | 3 |
| S7 | The reviewer approves and the run finishes with the write applied once | sdk | 4 | 4 |
| S8 | A rejected write stops the run with the reviewer's reason | sdk | 5 | 5 |
| S9 | A run whose agent step wants a write waits, and the write shows waiting for the reviewer | cli | 2 | 2 |
| S10 | The person who started the run cannot approve its write | cli | 3 | 3 |
| S11 | The reviewer approves and the run finishes with the write applied once | cli | 4 | 4 |
| S12 | A rejected write stops the run with the reviewer's reason | cli | 5 | 5 |
| S13 | A run whose agent step wants a write waits, and the write shows waiting for the reviewer | ui | 2 | 2 |
| S14 | The person who started the run cannot approve its write | ui | 3 | 3 |
| S15 | The reviewer approves and the run finishes with the write applied once | ui | 4 | 4 |
| S16 | A rejected write stops the run with the reviewer's reason | ui | 5 | 5 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the workflow and starts the run | Builder | the `builder` profile |
| Maya Okafor, who decides held writes | Approver | the `approver` profile |

## The workflow file

The run writes this file next to the code before it starts. `ACCOUNT_DESK` stands for the id of the agent named Account
desk; step 1 puts it in.

```yaml title="workflow.yaml"
schemaVersion: 2
id: freeze_disputed_account
name: Freeze a disputed account
nodes:
- id: start
  type: ops.trigger.request
  typeVersion: 1
  parameters:
    inputSchema:
      type: object
      required: [account]
- id: freeze
  type: ops.ai.agent
  typeVersion: 1
  name: Freeze the account
  parameters:
    agent: ACCOUNT_DESK
    prompt: Freeze the disputed account.
    input:
      account: $.input.account
- id: frozen
  type: ops.flow.end
  typeVersion: 1
  parameters:
    outcome: frozen
- id: stopped
  type: ops.flow.end
  typeVersion: 1
  parameters:
    outcome: stopped
connections:
- { from: { node: start, port: payload }, to: { node: freeze, port: in } }
- { from: { node: freeze, port: ok }, to: { node: frozen, port: in } }
- { from: { node: freeze, port: error }, to: { node: stopped, port: in } }
```

## Before you start

```python tab="Python" tab-group="language"
import json
from pathlib import Path

import pytest
from ops_ai import OpsAI
from ops_ai.errors import Forbidden

james = OpsAI.from_login("builder")
maya = OpsAI.from_login("approver")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { parse } from 'yaml';
import { Forbidden, OpsAI } from '@chanl-ai/ops-ai';

const james = OpsAI.fromLogin('builder');
const maya = OpsAI.fromLogin('approver');
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
```

## Steps

### 1. Add the agent to the workflow and publish it

James finds Account desk, writes its id into the file and publishes the workflow, so a live run uses it.

```python tab="Python" tab-group="language"
# The workflow names the agent by id, so the file is completed from the team's own agent list.
desk = next(james.agents.list(search="Account desk"))
text = Path("workflow.yaml").read_text().replace("ACCOUNT_DESK", desk["id"])
Path("workflow.yaml").write_text(text)

james.workflows.apply("workflow.yaml")
assert james.workflows.publish("freeze_disputed_account")["status"] == "approved"
```

```ts tab="TypeScript"
// The workflow names the agent by id, so the file is completed from the team's own agent list.
const desk = (await james.agents.list({ search: 'Account desk' }).next()).value;
const text = readFileSync('workflow.yaml', 'utf8').replace('ACCOUNT_DESK', desk.id);
writeFileSync('workflow.yaml', text);

await james.workflows.apply(parse(text));
assert.equal((await james.workflows.publish('freeze_disputed_account')).status, 'approved');
```

```bash tab="CLI"
# The workflow names the agent by id, so the file is completed from the team's own agent list.
DESK=$(opsai agents --json list --search "Account desk" | jq -r '.[0].id')
sed -i.bak "s/ACCOUNT_DESK/$DESK/" workflow.yaml
opsai workflows --json apply workflow.yaml | jq -e '.workflowId == "freeze_disputed_account"'
opsai workflows --json publish freeze_disputed_account | jq -e '.status == "approved"'
```

Expected: the workflow is live. The agent step has an `ok` and an `error` port; nothing in the file says the write waits.

### 2. Run it and see the write held for the reviewer

The run starts live, so the agent's write is real. The agent decides to freeze the account; the write needs approval, so
the run stops at the step and the write shows in the reviewer's Human Tasks.

```python tab="Python" tab-group="language"
# A live run, because a test run never reaches the bank and would hold nothing.
started = james.runs.start("freeze_disputed_account", input={"account": "CHQ-2219"}, mode="live")
waiting = james.runs.wait(started["runId"])
assert waiting["status"] == "waiting", waiting
task = waiting["taskId"]

assert started["runId"] in [t.get("runId") for t in maya.tasks.list(view="open")]
```

```ts tab="TypeScript"
// A live run, because a test run never reaches the bank and would hold nothing.
const started = await james.runs.start('freeze_disputed_account', { input: { account: 'CHQ-2219' }, mode: 'live' });
const waiting = await james.runs.wait(started.runId);
assert.equal(waiting.status, 'waiting', JSON.stringify(waiting));
const task = waiting.taskId;

const open = [];
for await (const t of maya.tasks.list({ view: 'open' })) open.push(t.runId);
assert.ok(open.includes(started.runId));
```

```bash tab="CLI"
# A live run, because a test run never reaches the bank and would hold nothing.
RUN=$(opsai runs --json start freeze_disputed_account --input '{"account": "CHQ-2219"}' --live --wait)
jq -e '.status == "waiting"' <<<"$RUN"
TASK=$(jq -r .taskId <<<"$RUN")
opsai tasks --profile approver --json list --view open | jq -e --arg r "$(jq -r .id <<<"$RUN")" 'any(.[]; .runId == $r)'
```

Expected: the run is `waiting` and names a task; Maya's open queue lists the run's held write. The bank has received
nothing; only the API script reads the bank itself, here and in steps 4 and 5.

### 3. The person who started the run cannot approve its write

```python tab="Python" tab-group="language"
# The two-person rule: whoever started the run does not decide its write.
with pytest.raises(Forbidden):
    james.tasks.approve(task, password="northfield-demo")
```

```ts tab="TypeScript"
// The two-person rule: whoever started the run does not decide its write.
await assert.rejects(james.tasks.approve(task, { password: 'northfield-demo' }), Forbidden);
```

```bash tab="CLI"
# The two-person rule: whoever started the run does not decide its write.
if echo northfield-demo | opsai tasks approve "$TASK" --password-stdin; then exit 1; fi
```

Expected: refused (403) with "someone else has to decide it"; the run is still waiting.

### 4. The reviewer approves and the run finishes

```python tab="Python" tab-group="language"
# The password answers the step-up a write asks of whoever approves it.
maya.tasks.approve(task, password="northfield-demo")
done = james.runs.wait(started["runId"])
assert (done["status"], done["outcome"]) == ("succeeded", "frozen"), done
```

```ts tab="TypeScript"
// The password answers the step-up a write asks of whoever approves it.
await maya.tasks.approve(task, { password: 'northfield-demo' });
const done = await james.runs.wait(started.runId);
assert.deepEqual([done.status, done.outcome], ['succeeded', 'frozen']);
```

```bash tab="CLI"
# The password answers the step-up a write asks of whoever approves it.
echo northfield-demo | opsai tasks --profile approver approve "$TASK" --password-stdin
opsai runs events "$(jq -r .id <<<"$RUN")" > /dev/null   # follows the run until it ends
opsai runs --json show "$(jq -r .id <<<"$RUN")" | jq -e '.status == "succeeded" and .outcome == "frozen"'
```

Expected: the run ends `frozen`, with the step's `ok` port taken; the bank received one hold, placed once.

### 5. A rejected write stops the run with the reason

```python tab="Python" tab-group="language"
# A rejection needs a reason, and the run carries it to the person who started it.
second = james.runs.start("freeze_disputed_account", input={"account": "CHQ-2219"}, mode="live")
held = james.runs.wait(second["runId"])
reason = "The account is under review, do not freeze it."
maya.tasks.decide(held["taskId"], "rejected", reason=reason)
stopped = james.runs.wait(second["runId"])
assert stopped["outcome"] == "stopped" and reason in json.dumps(stopped), stopped
```

```ts tab="TypeScript"
// A rejection needs a reason, and the run carries it to the person who started it.
const second = await james.runs.start('freeze_disputed_account', { input: { account: 'CHQ-2219' }, mode: 'live' });
const held = await james.runs.wait(second.runId);
const reason = 'The account is under review, do not freeze it.';
await maya.tasks.decide(held.taskId, 'rejected', { reason });
const stopped = await james.runs.wait(second.runId);
assert.ok(stopped.outcome === 'stopped' && JSON.stringify(stopped).includes(reason), JSON.stringify(stopped));
```

```bash tab="CLI"
# A rejection needs a reason, and the run carries it to the person who started it.
HELD=$(opsai runs --json start freeze_disputed_account --input '{"account": "CHQ-2219"}' --live --wait)
REASON="The account is under review, do not freeze it."
opsai tasks --profile approver decide "$(jq -r .taskId <<<"$HELD")" rejected --reason "$REASON"
opsai runs events "$(jq -r .id <<<"$HELD")" > /dev/null
opsai runs --json show "$(jq -r .id <<<"$HELD")" | jq -e --arg r "$REASON" '.outcome == "stopped" and (tostring | contains($r))'
```

Expected: the run takes the step's `error` port and ends `stopped`; the reviewer's reason is on the step. The bank still holds only the first run's hold.

## Gaps

This page does not pass while a row here is open. Each open gap is a product change tracked on its own; no test helper stands in for it.

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|

## What proves it

> [!IMPORTANT]
> Step 2 fails while the agent step cannot wait for a person: the run ends at once on the step's error port instead of
> `waiting`, and the reviewer's queue is empty. Step 4 alone could pass on a step that applies the write without
> asking.

## In the console

James opens the run from Workflows > Runs and sees it waiting on the Freeze the account step. Maya opens Human
Tasks, sees the held write with the account and the agent that asked, and approves it or rejects it with a reason; James
sees no Approve of his own on it. The run then finishes, or stops with her reason shown on the step. The console steps
are `agents-service/scripts/test-uc-966-ui.mjs`, at 1440 and 390 wide, as James and as Maya.

## Details

| | |
|---|---|
| Services the run starts | platform, agents and tools services, models on the fake OpenAI, the bank's fake, an agent step worker; the agents_v2 flag is on |
| API script | `docs/usecases/agents-service/scripts/test-uc-966-api.py` |
| Console script | `docs/usecases/agents-service/scripts/test-uc-966-ui.mjs` |
