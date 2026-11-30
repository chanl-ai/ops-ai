# Test-run a workflow and read why it failed

Status: draft. In this example we will check a three-step workflow kept in a file, save it as a draft, test-run a support request from a software company's billing app, see a request without an email refused by the field's name, and read why a second workflow's test run failed. It assumes a signed-in builder.

| Use case | |
|---|---|
| Id | `uc-623` |
| Area | Workflows |
| Runs | api, Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-623` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder checks, saves and test-runs a workflow, is refused a request without its email, and reads why a failed test run failed | api | 1-5 | 4, 5 |
| S2 | A developer does the same with the Python and TypeScript SDKs | sdk | 1-5 | 4, 5 |
| S3 | A developer does the same from a file with `opsai` | cli | 1-5 | 4, 5 |
| S4 | A builder test-runs from the workflow's page and the run page says it failed, at which step, in words | ui | 6 | 6 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the workflow | Builder | the `builder` profile |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import BadRequest, RunFailed
import pytest

ops = OpsAI(profile="builder")
NORMALIZE = """
schemaVersion: 2
id: normalize_support_request
name: Normalize a support request
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, parameters: {inputSchema: {type: object, required: [customerEmail, subject, message]}}}
- {id: map, type: ops.data.set, typeVersion: 1, parameters: {values: {customer.email: "$.input.customerEmail", title: "$.input.subject", body: "$.input.message"}}}
- {id: done, type: ops.flow.end, typeVersion: 1, parameters: {outcome: accepted}}
connections:
- {from: {node: start, port: payload}, to: {node: map, port: in}}
- {from: {node: map, port: out}, to: {node: done, port: in}}
"""
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = new OpsAI({ profile: 'builder' });
const node = (id: string, type: string, parameters: object = {}, name?: string) => ({ id, type, typeVersion: 1, parameters, ...(name ? { name } : {}) });
const link = (from: string, port: string, to: string) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });
const normalize = {
  schemaVersion: 2,
  id: 'normalize_support_request',
  name: 'Normalize a support request',
  nodes: [
    node('start', 'ops.trigger.request', { inputSchema: { type: 'object', required: ['customerEmail', 'subject', 'message'] } }),
    node('map', 'ops.data.set', { values: { 'customer.email': '$.input.customerEmail', title: '$.input.subject', body: '$.input.message' } }),
    node('done', 'ops.flow.end', { outcome: 'accepted' }),
  ],
  connections: [link('start', 'payload', 'map'), link('map', 'out', 'done')],
};
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
cat > normalize.yaml <<'YAML'
schemaVersion: 2
id: normalize_support_request
name: Normalize a support request
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, parameters: {inputSchema: {type: object, required: [customerEmail, subject, message]}}}
- {id: map, type: ops.data.set, typeVersion: 1, parameters: {values: {customer.email: "$.input.customerEmail", title: "$.input.subject", body: "$.input.message"}}}
- {id: done, type: ops.flow.end, typeVersion: 1, parameters: {outcome: accepted}}
connections:
- {from: {node: start, port: payload}, to: {node: map, port: in}}
- {from: {node: map, port: out}, to: {node: done, port: in}}
YAML
```

## Steps

### 1. Check the workflow

```python tab="Python" tab-group="language"
# Checking first finds a wiring mistake before anything is saved.
check = ops.workflows.validate(NORMALIZE)
assert check.ok, check.errors
```

```ts tab="TypeScript"
// Checking first finds a wiring mistake before anything is saved.
const check = await ops.workflows.validate(normalize);
assert.ok(check.ok, JSON.stringify(check.errors));
```

```bash tab="CLI"
# Checking first finds a wiring mistake before anything is saved.
opsai workflows --json validate normalize.yaml | jq -e '.ok'
```

Expected: no errors.

### 2. Save it as a draft

```python tab="Python" tab-group="language"
# A draft is stored but not live, so a test run can try it without a customer's data moving.
saved = ops.workflows.apply(NORMALIZE)
assert saved["workflowId"] == "normalize_support_request"
```

```ts tab="TypeScript"
// A draft is stored but not live, so a test run can try it without a customer's data moving.
const saved = await ops.workflows.apply(normalize);
assert.equal(saved.workflowId, 'normalize_support_request');
```

```bash tab="CLI"
# A draft is stored but not live, so a test run can try it without a customer's data moving.
opsai workflows --json apply normalize.yaml | jq -e '.workflowId == "normalize_support_request"'
```

Expected: the draft is stored under its id.

### 3. Test-run a request from the billing app

```python tab="Python" tab-group="language"
# A test run reaches no real system, so the builder sees the outcome before any customer does.
request = {"customerEmail": "ada@example.test", "subject": "Invoice 4471", "message": "I was charged twice."}
run = ops.workflows.run("normalize_support_request", input=request, mode="test", wait=True)
assert (run["status"], run["outcome"]) == ("succeeded", "accepted")
```

```ts tab="TypeScript"
// A test run reaches no real system, so the builder sees the outcome before any customer does.
const request = { customerEmail: 'ada@example.test', subject: 'Invoice 4471', message: 'I was charged twice.' };
const run = await ops.workflows.run('normalize_support_request', { input: request, mode: 'test', wait: true });
assert.deepEqual([run.status, run.outcome], ['succeeded', 'accepted']);
```

```bash tab="CLI"
# A test run reaches no real system, so the builder sees the outcome before any customer does.
echo '{"customerEmail": "ada@example.test", "subject": "Invoice 4471", "message": "I was charged twice."}' > request.json
opsai workflows --json run normalize_support_request --input request.json --test --wait \
  | jq -e '.status == "succeeded" and .outcome == "accepted"'
```

Expected: the run succeeds with the outcome `accepted`.

### 4. A request without an email is refused by name

```python tab="Python" tab-group="language"
# The refusal names the missing field, so the caller fixes the request instead of guessing.
with pytest.raises(BadRequest) as refused:
    ops.workflows.run("normalize_support_request", input={"subject": "Invoice 4471", "message": "?"}, mode="test")
assert refused.value.code == "invalid_input"
assert refused.value.details["path"] == "customerEmail"
```

```ts tab="TypeScript"
// The refusal names the missing field, so the caller fixes the request instead of guessing.
await assert.rejects(
  ops.workflows.run('normalize_support_request', { input: { subject: 'Invoice 4471', message: '?' }, mode: 'test' }),
  (e: any) => e.code === 'invalid_input' && e.details.path === 'customerEmail',
);
```

```bash tab="CLI"
# The refusal names the missing field, so the caller fixes the request instead of guessing.
echo '{"subject": "Invoice 4471", "message": "?"}' > no-email.json
if refused=$(opsai workflows run normalize_support_request --input no-email.json --test 2>&1); then exit 1; fi
grep -q '^invalid_input: customerEmail:' <<<"$refused"
```

Expected: refused with `invalid_input` at `customerEmail`; no run starts.

### 5. Read why a test run failed

```python tab="Python" tab-group="language"
# A step that finds no email leaves by its error port to an End marked as a failure; the run says which step and End.
reply = """
schemaVersion: 2
id: reply_to_a_request
name: Reply to a request
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1}
- {id: pick, type: ops.data.transform, typeVersion: 1, name: Read the customer email, parameters: {expression: "$.input.customer.email", as: email}}
- {id: found, type: ops.flow.end, typeVersion: 1, name: Found}
- {id: no_email, type: ops.flow.end, typeVersion: 1, name: No email, parameters: {outcome: no_email, result: failed}}
connections:
- {from: {node: start, port: payload}, to: {node: pick, port: in}}
- {from: {node: pick, port: out}, to: {node: found, port: in}}
- {from: {node: pick, port: error}, to: {node: no_email, port: in}}
"""
ops.workflows.apply(reply)
started = ops.runs.start("reply_to_a_request", input={"subject": "Card not working"}, mode="test")
with pytest.raises(RunFailed) as failed:
    ops.runs.wait(started["runId"], check=True)
assert (failed.value.kind, failed.value.code, failed.value.retryable) == ("refused", "ended_as_failure", False)
assert failed.value.step == "Read the customer email"
assert failed.value.user_message == "This stopped where the workflow says to stop."
```

```ts tab="TypeScript"
// A step that finds no email leaves by its error port to an End marked as a failure; the run says which step and End.
const reply = {
  schemaVersion: 2,
  id: 'reply_to_a_request',
  name: 'Reply to a request',
  nodes: [
    node('start', 'ops.trigger.request'),
    node('pick', 'ops.data.transform', { expression: '$.input.customer.email', as: 'email' }, 'Read the customer email'),
    node('found', 'ops.flow.end', {}, 'Found'),
    node('no_email', 'ops.flow.end', { outcome: 'no_email', result: 'failed' }, 'No email'),
  ],
  connections: [link('start', 'payload', 'pick'), link('pick', 'out', 'found'), link('pick', 'error', 'no_email')],
};
await ops.workflows.apply(reply);
const started = await ops.runs.start('reply_to_a_request', { input: { subject: 'Card not working' }, mode: 'test' });
await assert.rejects(ops.runs.wait(started.runId, { check: true }), (e: any) => {
  assert.deepEqual([e.kind, e.code, e.retryable], ['refused', 'ended_as_failure', false]);
  assert.equal(e.step, 'Read the customer email');
  assert.equal(e.userMessage, 'This stopped where the workflow says to stop.');
  return true;
});
```

```bash tab="CLI"
# The command line exits with the refused status and says in one line which step stopped it.
cat > reply.yaml <<'YAML'
schemaVersion: 2
id: reply_to_a_request
name: Reply to a request
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1}
- {id: pick, type: ops.data.transform, typeVersion: 1, name: Read the customer email, parameters: {expression: "$.input.customer.email", as: email}}
- {id: found, type: ops.flow.end, typeVersion: 1, name: Found}
- {id: no_email, type: ops.flow.end, typeVersion: 1, name: No email, parameters: {outcome: no_email, result: failed}}
connections:
- {from: {node: start, port: payload}, to: {node: pick, port: in}}
- {from: {node: pick, port: out}, to: {node: found, port: in}}
- {from: {node: pick, port: error}, to: {node: no_email, port: in}}
YAML
opsai workflows apply reply.yaml > /dev/null
code=0
said=$(opsai runs start reply_to_a_request --input '{"subject": "Card not working"}' --wait 2>&1) || code=$?
[ "$code" = 3 ]
grep -q 'refused/ended_as_failure' <<<"$said"
grep -q 'Read the customer email' <<<"$said"
```

Expected: the failure is `refused`, code `ended_as_failure`, not retryable, at the step "Read the customer email", with the sentence an end user may read and no step id or code in it.

## Gaps

None open.

## What proves it

> [!IMPORTANT]
> Step 4 fails if the request trigger stops checking its schema: the run starts and nothing is raised. Step 5 fails if a
> run that stopped at its own failed End is reported as an app failing, or if the sentence for an end user carries the
> step id, the code or an exception name. Step 3 alone could pass on a workflow that accepts anything.

## In the console

The ui layer is step 6 in `ui.mjs`: James test-runs the failing workflow from its page and the run page says it failed
at the step, in words.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no model is called |
| Replaces | `uc-workflows-2`, and the flat page and two scripts of `uc-623` |
