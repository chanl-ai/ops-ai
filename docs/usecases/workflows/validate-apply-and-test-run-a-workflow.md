# Test-run a workflow from a file

Status: draft for review.

In this example we will check a three-step workflow kept in a file, save it as a draft, test-run a support request from a software company's billing app, see a request without an email refused by the field's name, and add an agent step that drafts the reply. It assumes a signed-in builder, the workflow file below, and a published agent named Account desk.

| Use case | |
|---|---|
| Id | `uc-623` |
| Area | Workflows |
| Runs | Python, TypeScript, CLI |
| Run it | `make usecase-test UC=uc-623` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The support operations builder | Builder | the `builder` profile |

## The workflow file

The run writes this file next to the code before it starts. It is the same file as the example folder's
`resources/workflow.yaml`, cut to its three steps.

```yaml title="workflow.yaml"
schemaVersion: 2
id: normalize_support_request
name: Normalize a support request
nodes:
- id: start
  type: ops.trigger.request
  typeVersion: 1
  parameters:
    inputSchema:
      type: object
      required: [customerEmail, subject, message]
- id: map
  type: ops.data.set
  typeVersion: 1
  parameters:
    values:
      customer.email: $.input.customerEmail
      title: $.input.subject
      body: $.input.message
- id: done
  type: ops.flow.end
  typeVersion: 1
  parameters:
    outcome: accepted
connections:
- { from: { node: start, port: payload }, to: { node: map, port: in } }
- { from: { node: map, port: out }, to: { node: done, port: in } }
```

The agent step of step 5 sits in a second file with the same id and one more step. `ACCOUNT_DESK` stands for the id of
the agent named Account desk; step 5 puts it in.

```yaml title="workflow-with-reply.yaml"
schemaVersion: 2
id: normalize_support_request
name: Normalize a support request
nodes:
- id: start
  type: ops.trigger.request
  typeVersion: 1
  parameters:
    inputSchema:
      type: object
      required: [customerEmail, subject, message]
- id: map
  type: ops.data.set
  typeVersion: 1
  parameters:
    values:
      customer.email: $.input.customerEmail
      title: $.input.subject
      body: $.input.message
- id: reply
  type: ops.ai.agent
  typeVersion: 1
  name: Draft the reply
  parameters:
    agent: ACCOUNT_DESK
    prompt: Draft a short reply to this customer's message.
    input:
      message: $.input.message
- id: done
  type: ops.flow.end
  typeVersion: 1
  parameters:
    outcome: accepted
- id: failed
  type: ops.flow.end
  typeVersion: 1
  parameters:
    outcome: failed
connections:
- { from: { node: start, port: payload }, to: { node: map, port: in } }
- { from: { node: map, port: out }, to: { node: reply, port: in } }
- { from: { node: reply, port: ok }, to: { node: done, port: in } }
- { from: { node: reply, port: error }, to: { node: failed, port: in } }
```

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import BadRequest
import pytest
from pathlib import Path

ops = OpsAI(profile="builder")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { parse } from 'yaml';
import { OpsAI } from '@chanl-ai/ops-ai';

// The TypeScript SDK takes the definition as an object; the script reads the YAML with its own parser.
const ops = new OpsAI({ profile: 'builder' });
const definition = parse(readFileSync('workflow.yaml', 'utf8'));
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
```

## Steps

### 1. Check the file

```python tab="Python" tab-group="language"
check = ops.workflows.validate("workflow.yaml")
assert check.ok, check.errors
```

```ts tab="TypeScript"
const check = await ops.workflows.validate(definition);
assert.ok(check.ok, JSON.stringify(check.errors));
```

```bash tab="CLI"
opsai workflows --json validate workflow.yaml | jq -e '.ok'
```

Expected: no errors.

### 2. Save it as a draft

```python tab="Python" tab-group="language"
saved = ops.workflows.apply("workflow.yaml")
assert saved["workflowId"] == "normalize_support_request"
```

```ts tab="TypeScript"
const saved = await ops.workflows.apply(definition);
assert.equal(saved.workflowId, 'normalize_support_request');
```

```bash tab="CLI"
opsai workflows --json apply workflow.yaml | jq -e '.workflowId == "normalize_support_request"'
```

Expected: the draft is stored under its id; running `apply` again with the same file changes nothing.

### 3. Test-run a request from the billing app

```python tab="Python" tab-group="language"
request = {"customerEmail": "ada@example.test", "subject": "Invoice 4471", "message": "I was charged twice."}
run = ops.workflows.run("normalize_support_request", input=request, mode="test", wait=True)
assert (run["status"], run["outcome"]) == ("succeeded", "accepted")
```

```ts tab="TypeScript"
const request = { customerEmail: 'ada@example.test', subject: 'Invoice 4471', message: 'I was charged twice.' };
const run = await ops.workflows.run('normalize_support_request', { input: request, mode: 'test', wait: true });
assert.deepEqual([run.status, run.outcome], ['succeeded', 'accepted']);
```

```bash tab="CLI"
echo '{"customerEmail": "ada@example.test", "subject": "Invoice 4471", "message": "I was charged twice."}' > request.json
opsai workflows --json run normalize_support_request --input request.json --test --wait \
  | jq -e '.status == "succeeded" and .outcome == "accepted"'
```

Expected: the run succeeds with the outcome `accepted`. A test run reaches no real system.

### 4. A request without an email is refused by name

```python tab="Python" tab-group="language"
with pytest.raises(BadRequest) as refused:
    ops.workflows.run("normalize_support_request", input={"subject": "Invoice 4471", "message": "?"}, mode="test")
assert refused.value.code == "invalid_input"
assert refused.value.details["path"] == "customerEmail"
```

```ts tab="TypeScript"
await assert.rejects(
  ops.workflows.run('normalize_support_request', { input: { subject: 'Invoice 4471', message: '?' }, mode: 'test' }),
  // A function, not an object: assert.rejects compares a nested object whole, and details also lists what is missing.
  (e) => e.code === 'invalid_input' && e.details.path === 'customerEmail',
);
```

```bash tab="CLI"
echo '{"subject": "Invoice 4471", "message": "?"}' > no-email.json
if refused=$(opsai workflows run normalize_support_request --input no-email.json --test 2>&1); then exit 1; fi
grep -q '^invalid_input: customerEmail:' <<<"$refused"
```

Expected: refused with `invalid_input` at `customerEmail`; no run starts.

### 5. Add an agent step that drafts the reply

The builder puts the agent after the mapping, saves the new draft and test-runs the same request. The step runs the
agent's own turn.

```python tab="Python" tab-group="language"
# The step names the agent by id, so the file is completed from the team's own agent list.
desk = next(ops.agents.list(search="Account desk"))
text = Path("workflow-with-reply.yaml").read_text().replace("ACCOUNT_DESK", desk["id"])
Path("workflow-with-reply.yaml").write_text(text)

assert ops.workflows.validate("workflow-with-reply.yaml").ok
ops.workflows.apply("workflow-with-reply.yaml")
run = ops.workflows.run("normalize_support_request", input=request, mode="test", wait=True)
reply = next(s for s in run["steps"] if s["nodeId"] == "reply")
assert (run["outcome"], reply["port"]) == ("accepted", "ok"), reply
```

```ts tab="TypeScript"
// The step names the agent by id, so the file is completed from the team's own agent list.
const desk = (await ops.agents.list({ search: 'Account desk' }).next()).value;
const withReply = readFileSync('workflow-with-reply.yaml', 'utf8').replace('ACCOUNT_DESK', desk.id);
writeFileSync('workflow-with-reply.yaml', withReply);

assert.ok((await ops.workflows.validate(parse(withReply))).ok);
await ops.workflows.apply(parse(withReply));
const replied = await ops.workflows.run('normalize_support_request', { input: request, mode: 'test', wait: true });
const reply = replied.steps.find((s) => s.nodeId === 'reply');
assert.deepEqual([replied.outcome, reply.port], ['accepted', 'ok']);
```

```bash tab="CLI"
# The step names the agent by id, so the file is completed from the team's own agent list.
DESK=$(opsai agents --json list --search "Account desk" | jq -r '.[0].id')
sed -i.bak "s/ACCOUNT_DESK/$DESK/" workflow-with-reply.yaml
opsai workflows --json validate workflow-with-reply.yaml | jq -e '.ok'
opsai workflows --json apply workflow-with-reply.yaml | jq -e '.workflowId == "normalize_support_request"'
opsai workflows --json run normalize_support_request --input request.json --test --wait \
  | jq -e '.outcome == "accepted" and any(.steps[]; .nodeId == "reply" and .port == "ok")'
```

Expected: the run ends `accepted` and the Draft the reply step took its `ok` port with the agent's answer.

## Gaps

This page does not pass while a row here is open. Each open gap is a product change tracked on its own; no test helper stands in for it.

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|

## What proves it

> [!IMPORTANT]
> Step 4 fails if the request trigger stops checking its schema: the run starts and `pytest.raises` reports that
> nothing was raised. Step 3 alone could pass on a workflow that accepts anything. Step 5 fails if the agent step is
> not in the saved draft or the agent cannot answer: its `ok` port is not taken, or `reply` is not among the run's steps.

## Details

| | |
|---|---|
| Services the run starts | platform, agents and tools services, models on the fake OpenAI, the bank's fake, an agent step worker; no real model is called |
| Example folder | `examples/workflows/01-normalize-a-request/` holds the same workflow for copying |
| Replaces | `docs/usecases/agents-service/scripts/test-uc-623-sdk.py` and `test-uc-623-cli.py`, deleted when this page passes |
