# Fill in a shared form signed out

Status: draft. In this example, a person with a shared link, signed out, fills a hosted form that starts a workflow with a knowledge source and a tool, a reviewer approves the hold, and the run finishes with a case. It assumes a signed-in builder and approver; the console steps use the demo's workflow, the SDK steps make their own with a review and no tool or knowledge source.

| Use case | |
|---|---|
| Id | `uc-756` |
| Area | Workflows |
| Runs | api, Python, TypeScript; console steps in `ui.mjs`; the api script is still in agents-service/scripts |
| Run it | `make usecase-test UC=uc-756` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A signed-out person fills the shared form and gets the thank-you; the run reads the account and the knowledge source, waits for Maya, and finishes held with a case | ui | 1-4 | 1, 3, 4 |
| S2 | A developer shares a workflow as a form, a signed-out client opens it and submits, a wrong link is refused, and the run waits for an approver and finishes | sdk | 1-4 | 2, 3, 4 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who shares the workflow as a form | Builder | the `builder` profile |
| Maya Okafor, who approves the hold | Approver | the `approver` profile |
| A bank customer with the link | Signed out | no profile |

## Before you start

The ui layer starts its own stack on the scripted model with platform sign-in and signs in on the login page. The Python and TypeScript steps sign in as the saved profiles on the stack the page starts and make their own workflow; the customer is a client with no sign-in. There is no CLI tab: a signed-out customer has no command line, and `opsai workflows form` is planned (see Gaps). No real model is called.

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import OpsError

builder = OpsAI(profile="builder")
approver = OpsAI(profile="approver")
customer = OpsAI(profile="builder", access_token="", team="")
HOLD = """
schemaVersion: 2
id: hold_my_account
name: Hold my account
nodes:
- id: start
  type: ops.trigger.request
  typeVersion: 1
  name: Form
  parameters:
    inputSchema:
      type: object
      title: Hold my account
      required: [accountId, reason]
      properties:
        accountId: {type: string, title: Account number}
        reason: {type: string, title: What happened}
- {id: review, type: ops.flow.humanReview, typeVersion: 1, name: Hold this account, parameters: {title: "Hold {$.input.accountId}?"}}
- {id: held, type: ops.flow.end, typeVersion: 1, name: Held, parameters: {outcome: held}}
- {id: declined, type: ops.flow.end, typeVersion: 1, name: Declined, parameters: {outcome: declined}}
connections:
- {from: {node: start, port: payload}, to: {node: review, port: in}}
- {from: {node: review, port: approve}, to: {node: held, port: in}}
- {from: {node: review, port: reject}, to: {node: declined, port: in}}
"""
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const builder = new OpsAI({ profile: 'builder' });
const approver = new OpsAI({ profile: 'approver' });
const customer = new OpsAI({ profile: 'builder', accessToken: '', team: '' });
const node = (id: string, type: string, name: string, parameters: object) => ({ id, type, typeVersion: 1, name, parameters });
const wire = (from: string, port: string, to: string) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });
const HOLD = {
  schemaVersion: 2,
  id: 'hold_my_account',
  name: 'Hold my account',
  nodes: [
    node('start', 'ops.trigger.request', 'Form', {
      inputSchema: {
        type: 'object',
        title: 'Hold my account',
        required: ['accountId', 'reason'],
        properties: { accountId: { type: 'string', title: 'Account number' }, reason: { type: 'string', title: 'What happened' } },
      },
    }),
    node('review', 'ops.flow.humanReview', 'Hold this account', { title: 'Hold {$.input.accountId}?' }),
    node('held', 'ops.flow.end', 'Held', { outcome: 'held' }),
    node('declined', 'ops.flow.end', 'Declined', { outcome: 'declined' }),
  ],
  connections: [wire('start', 'payload', 'review'), wire('review', 'approve', 'held'), wire('review', 'reject', 'declined')],
};
```

## Steps

### 1. The builder shares the workflow as a form with a link

```python tab="Python" tab-group="language"
# The link carries its own token, so nobody has to sign in to reach it and the builder can expire or cap it.
builder.workflows.apply(HOLD)
builder.workflows.publish("hold_my_account")
form = builder.raw.agents.forms_create_form("hold_my_account", {"mode": "link", "expiresInDays": 7, "dailyCap": 20, "title": "Hold my account", "afterText": "Thanks, we have your request."})
slug, token = form["slug"], form["token"]
assert slug and token and [f["id"] for f in builder.workflows.forms("hold_my_account")] == [form["id"]]
```

```ts tab="TypeScript"
// The link carries its own token, so nobody has to sign in to reach it and the builder can expire or cap it.
await builder.workflows.apply(HOLD);
await builder.workflows.publish('hold_my_account');
const form: any = await builder.raw.agents.forms_create_form({ path: { workflow_id: 'hold_my_account' }, body: { mode: 'link', expiresInDays: 7, dailyCap: 20, title: 'Hold my account', afterText: 'Thanks, we have your request.' } });
const { slug, token } = form;
const listed = await Array.fromAsync(builder.workflows.forms('hold_my_account'));
assert.ok(slug && token && listed.map((f: any) => f.id).join() === form.id);
```

### 2. A signed-out customer opens the link and a wrong token is refused

```python tab="Python" tab-group="language"
# The token, not a sign-in, is what lets a stranger in, so a guessed one must be refused.
page = customer.raw.agents.forms_public_form(slug, t=token)
try:
    customer.raw.agents.forms_public_form(slug, t="not-the-token")
    refused = None
except OpsError as e:
    refused = e.status
assert page["title"] == "Hold my account" and refused in (401, 403, 404)
```

```ts tab="TypeScript"
// The token, not a sign-in, is what lets a stranger in, so a guessed one must be refused.
const page: any = await customer.raw.agents.forms_public_form({ path: { slug }, query: { t: token } });
const refused = await customer.raw.agents.forms_public_form({ path: { slug }, query: { t: 'not-the-token' } }).then(() => 0, (e: any) => e.status);
assert.ok(page.title === 'Hold my account' && [401, 403, 404].includes(refused));
```

### 3. The submission starts a run that waits for a person

```python tab="Python" tab-group="language"
# The run belongs to the team and is stamped as the form's, so the builder can tell it from one started by hand.
customer.raw.agents.forms_submit_public(slug, {"values": {"accountId": "4471-0093", "reason": "Card lost in transit"}}, t=token)
runs = [r for r in builder.runs.list(workflow_id=["hold_my_account"]) if r["createdBy"] == f"trigger:form:{form['id']}"]
waiting = builder.runs.wait(runs[0]["id"])
assert len(runs) == 1 and waiting["status"] == "waiting" and waiting["taskId"]
```

```ts tab="TypeScript"
// The run belongs to the team and is stamped as the form's, so the builder can tell it from one started by hand.
await customer.raw.agents.forms_submit_public({ path: { slug }, query: { t: token }, body: { values: { accountId: '4471-0093', reason: 'Card lost in transit' } } });
const runs = (await Array.fromAsync(builder.runs.list({ workflow_id: ['hold_my_account'] }))).filter((r: any) => r.createdBy === `trigger:form:${form.id}`);
const waiting: any = await builder.runs.wait(runs[0].id);
assert.ok(runs.length === 1 && waiting.status === 'waiting' && waiting.taskId);
```

### 4. An approver decides and the run finishes held

```python tab="Python" tab-group="language"
# Nothing is held until a person of the team says so; the customer's submission alone never finishes the run.
approver.tasks.decide(waiting["taskId"], "approve", reason="The customer reported the card lost.")
finished = builder.runs.wait(runs[0]["id"])
assert (finished["status"], finished["outcome"]) == ("succeeded", "held")
```

```ts tab="TypeScript"
// Nothing is held until a person of the team says so; the customer's submission alone never finishes the run.
await approver.tasks.decide(waiting.taskId, 'approve', { reason: 'The customer reported the card lost.' });
const finished: any = await builder.runs.wait(runs[0].id);
assert.deepEqual([finished.status, finished.outcome], ['succeeded', 'held']);
```

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Share a workflow as a form from the command line (card: bugs-workflows) | 1-4 | CLI | `opsai workflows form` answers "planned", so there is no CLI tab | `sdk/python/src/ops_ai/_cli/workflows.py:104` |
| A named SDK call to share a form and to fill one in signed out (card: bugs-workflows) | 1-3 | Python, TypeScript | The tabs call the generated `forms_create_form`, `forms_public_form` and `forms_submit_public` through `raw` | `sdk/python/src/ops_ai/_workflows.py:146` |

## What proves it

> [!IMPORTANT]
> Each numbered check in ui.mjs fails when its part breaks; the first check of each file proves the setup the rest depend on. In the SDK tabs, step 2 fails when a wrong token opens the form, step 3 when the submission does not start a run stamped as the form's, and step 4 when the run does not finish held after the approval.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no real model is called |
| Replaces | the old `uc-756` page and its ui script (moved as it was); the api script in agents-service/scripts stays for the api layer |
