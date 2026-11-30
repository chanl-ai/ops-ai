# Run AI steps in a workflow

Status: draft. In this example, a team admin at a bank turns AI steps on, and a builder publishes a dispute mail workflow of four AI steps that classify, summarise, extract and draft on the scripted model, then reads what each step did. It assumes a signed-in builder and team admin; the console steps use the demo's workflows, the SDK and CLI steps make their own.

| Use case | |
|---|---|
| Id | `uc-262` |
| Area | Workflows |
| Runs | Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-262` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A team admin turns AI steps on in Policies, a builder publishes the workflow, and the run page shows each step's sheet: the fraud category, a summary with the amount, the fields read and a reply | ui | 0-4 | 1, 2, 3, 4 |
| S2 | A developer turns AI steps on, publishes the same workflow and reads each step's output from the run | sdk, cli | 1-3 | 2, 3 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| Priya Shah, who turns AI steps on for the team | Team admin | the `admin` profile |
| James Richardson, who builds and runs the workflow | Builder | the `builder` profile |

## Before you start

The ui layer starts its own stack on the scripted model with platform sign-in and signs in on the login page. The Python, TypeScript and CLI steps sign in as the saved profiles on the stack the page starts, which answers the AI steps from a scripted model. No real model is called.

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

admin = OpsAI(profile="admin")
builder = OpsAI(profile="builder")
DISPUTE_MAIL = """
schemaVersion: 2
id: dispute_mail
name: Dispute mail
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Mail received, parameters: {}}
- {id: sort, type: ops.ai.classify, typeVersion: 1, name: Classify, parameters: {text: "classify {$.input.body}", categories: [{name: fraud, description: The customer reports a payment they did not make}, {name: billing, description: A question about fees or a statement}]}}
- {id: gist, type: ops.ai.summarise, typeVersion: 1, name: Summarise, parameters: {text: "summary {$.input.body}"}}
- {id: facts, type: ops.ai.extractText, typeVersion: 1, name: Extract, parameters: {text: "fields {$.input.body}", fields: [{key: amount, type: money}, {key: merchant}, {key: date, type: date}]}}
- {id: reply, type: ops.ai.draft, typeVersion: 1, name: Draft, parameters: {text: "draft {$.input.body}", instructions: Tell the customer a dispute is open.}}
- {id: end_disputed, type: ops.flow.end, typeVersion: 1, name: Disputed, parameters: {outcome: disputed}}
- {id: end_billing, type: ops.flow.end, typeVersion: 1, name: Billing, parameters: {outcome: billing}}
- {id: end_person, type: ops.flow.end, typeVersion: 1, name: A person, parameters: {outcome: person}}
- {id: end_failed, type: ops.flow.end, typeVersion: 1, name: Failed, parameters: {outcome: failed}}
connections:
- {from: {node: start, port: payload}, to: {node: sort, port: in}}
- {from: {node: sort, port: fraud}, to: {node: gist, port: in}}
- {from: {node: sort, port: billing}, to: {node: end_billing, port: in}}
- {from: {node: sort, port: otherwise}, to: {node: end_person, port: in}}
- {from: {node: sort, port: error}, to: {node: end_failed, port: in}}
- {from: {node: gist, port: ok}, to: {node: facts, port: in}}
- {from: {node: gist, port: error}, to: {node: end_failed, port: in}}
- {from: {node: facts, port: ok}, to: {node: reply, port: in}}
- {from: {node: facts, port: error}, to: {node: end_failed, port: in}}
- {from: {node: reply, port: ok}, to: {node: end_disputed, port: in}}
- {from: {node: reply, port: error}, to: {node: end_failed, port: in}}
"""
MAIL = "UC262-MAIL Hi, I did not pay Acme 900.00 on 14 October. Ann Lee"
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const admin = new OpsAI({ profile: 'admin' });
const builder = new OpsAI({ profile: 'builder' });
const node = (id: string, type: string, name: string, parameters: object) => ({ id, type, typeVersion: 1, name, parameters });
const wire = (from: string, port: string, to: string) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });
const fraud = 'The customer reports a payment they did not make';
const DISPUTE_MAIL = {
  schemaVersion: 2,
  id: 'dispute_mail',
  name: 'Dispute mail',
  nodes: [
    node('start', 'ops.trigger.request', 'Mail received', {}),
    node('sort', 'ops.ai.classify', 'Classify', { text: 'classify {$.input.body}', categories: [{ name: 'fraud', description: fraud }, { name: 'billing', description: 'A question about fees or a statement' }] }),
    node('gist', 'ops.ai.summarise', 'Summarise', { text: 'summary {$.input.body}' }),
    node('facts', 'ops.ai.extractText', 'Extract', { text: 'fields {$.input.body}', fields: [{ key: 'amount', type: 'money' }, { key: 'merchant' }, { key: 'date', type: 'date' }] }),
    node('reply', 'ops.ai.draft', 'Draft', { text: 'draft {$.input.body}', instructions: 'Tell the customer a dispute is open.' }),
    ...['disputed', 'billing', 'person', 'failed'].map((o) => node(`end_${o}`, 'ops.flow.end', o, { outcome: o })),
  ],
  connections: [
    wire('start', 'payload', 'sort'), wire('sort', 'fraud', 'gist'), wire('sort', 'billing', 'end_billing'),
    wire('sort', 'otherwise', 'end_person'), wire('sort', 'error', 'end_failed'), wire('gist', 'ok', 'facts'),
    wire('gist', 'error', 'end_failed'), wire('facts', 'ok', 'reply'), wire('facts', 'error', 'end_failed'),
    wire('reply', 'ok', 'end_disputed'), wire('reply', 'error', 'end_failed'),
  ],
};
const MAIL = 'UC262-MAIL Hi, I did not pay Acme 900.00 on 14 October. Ann Lee';
```

```bash tab="CLI"
set -euo pipefail
cat > dispute-mail.yaml <<'YAML'
schemaVersion: 2
id: dispute_mail
name: Dispute mail
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Mail received, parameters: {}}
- {id: sort, type: ops.ai.classify, typeVersion: 1, name: Classify, parameters: {text: "classify {$.input.body}", categories: [{name: fraud, description: The customer reports a payment they did not make}, {name: billing, description: A question about fees or a statement}]}}
- {id: gist, type: ops.ai.summarise, typeVersion: 1, name: Summarise, parameters: {text: "summary {$.input.body}"}}
- {id: facts, type: ops.ai.extractText, typeVersion: 1, name: Extract, parameters: {text: "fields {$.input.body}", fields: [{key: amount, type: money}, {key: merchant}, {key: date, type: date}]}}
- {id: reply, type: ops.ai.draft, typeVersion: 1, name: Draft, parameters: {text: "draft {$.input.body}", instructions: Tell the customer a dispute is open.}}
- {id: end_disputed, type: ops.flow.end, typeVersion: 1, name: Disputed, parameters: {outcome: disputed}}
- {id: end_billing, type: ops.flow.end, typeVersion: 1, name: Billing, parameters: {outcome: billing}}
- {id: end_person, type: ops.flow.end, typeVersion: 1, name: A person, parameters: {outcome: person}}
- {id: end_failed, type: ops.flow.end, typeVersion: 1, name: Failed, parameters: {outcome: failed}}
connections:
- {from: {node: start, port: payload}, to: {node: sort, port: in}}
- {from: {node: sort, port: fraud}, to: {node: gist, port: in}}
- {from: {node: sort, port: billing}, to: {node: end_billing, port: in}}
- {from: {node: sort, port: otherwise}, to: {node: end_person, port: in}}
- {from: {node: sort, port: error}, to: {node: end_failed, port: in}}
- {from: {node: gist, port: ok}, to: {node: facts, port: in}}
- {from: {node: gist, port: error}, to: {node: end_failed, port: in}}
- {from: {node: facts, port: ok}, to: {node: reply, port: in}}
- {from: {node: facts, port: error}, to: {node: end_failed, port: in}}
- {from: {node: reply, port: ok}, to: {node: end_disputed, port: in}}
- {from: {node: reply, port: error}, to: {node: end_failed, port: in}}
YAML
MAIL='{"body": "UC262-MAIL Hi, I did not pay Acme 900.00 on 14 October. Ann Lee"}'
```

## Steps

### 1. AI steps are turned on and the workflow publishes

```python tab="Python" tab-group="language"
# AI steps are off for a team until an admin allows them, so the workflow cannot publish before this.
admin.policies.set("aiSteps", True)
builder = OpsAI(profile="builder")
builder.workflows.apply(DISPUTE_MAIL)
builder.workflows.publish("dispute_mail")
assert builder.workflows.get_definition("dispute_mail")["liveVersion"] == 1
```

```ts tab="TypeScript"
// AI steps are off for a team until an admin allows them, so the workflow cannot publish before this.
await admin.policies.set('aiSteps', true);
await builder.workflows.apply(DISPUTE_MAIL);
await builder.workflows.publish('dispute_mail');
const live: any = await builder.workflows.getDefinition('dispute_mail');
assert.equal(live.liveVersion, 1);
```

```bash tab="CLI"
# AI steps are off for a team until an admin allows them, so the workflow cannot publish before this.
OPS_PROFILE=admin opsai policies set aiSteps true > /dev/null
export OPS_PROFILE=builder
opsai workflows --json apply dispute-mail.yaml > /dev/null
opsai workflows --json publish dispute_mail > /dev/null
opsai workflows export dispute_mail --format json | jq -e '.nodes | length == 9'
```

### 2. The run ends as a dispute

```python tab="Python" tab-group="language"
# The classify step chose the fraud branch, so the run ends Disputed instead of reaching a person.
run = builder.workflows.run("dispute_mail", input={"body": MAIL}, mode="live", wait=True)
done = builder.runs.get(run["id"])
steps = {s["nodeId"]: s.get("output") or {} for s in done["steps"]}
assert done["outcome"] == "disputed" and steps["sort"]["category"] == "fraud"
```

```ts tab="TypeScript"
// The classify step chose the fraud branch, so the run ends Disputed instead of reaching a person.
const run = await builder.workflows.run('dispute_mail', { input: { body: MAIL }, mode: 'live', wait: true });
const done: any = await builder.runs.get(run.id);
const steps = Object.fromEntries(done.steps.map((s: any) => [s.nodeId, s.output ?? {}]));
assert.ok(done.outcome === 'disputed' && steps.sort.category === 'fraud');
```

```bash tab="CLI"
# The classify step chose the fraud branch, so the run ends Disputed instead of reaching a person.
echo "$MAIL" > mail.json
RUN=$(opsai workflows --json run dispute_mail --input mail.json --live --wait | jq -r .id)
opsai workflows --json inspect "$RUN" > done.json
jq -e '.outcome == "disputed" and ([.steps[] | select(.nodeId == "sort")][0].output.category == "fraud")' done.json
```

### 3. Each step's output says what it did

```python tab="Python" tab-group="language"
# Summary, fields and reply are what a reviewer reads in the run page, so each is checked for the facts of the mail.
assert "900.00" in steps["gist"]["summary"]
assert steps["facts"] == {"amount": 900.0, "merchant": "Acme", "date": "2026-10-14"}
assert "dispute" in steps["reply"]["body"]
```

```ts tab="TypeScript"
// Summary, fields and reply are what a reviewer reads in the run page, so each is checked for the facts of the mail.
assert.ok(steps.gist.summary.includes('900.00'));
assert.deepEqual(steps.facts, { amount: 900, merchant: 'Acme', date: '2026-10-14' });
assert.ok(steps.reply.body.includes('dispute'));
```

```bash tab="CLI"
# Summary, fields and reply are what a reviewer reads in the run page, so each is checked for the facts of the mail.
jq -e '[.steps[] | select(.nodeId == "gist")][0].output.summary | contains("900.00")' done.json
jq -e '[.steps[] | select(.nodeId == "facts")][0].output == {"amount": 900, "merchant": "Acme", "date": "2026-10-14"}' done.json
jq -e '[.steps[] | select(.nodeId == "reply")][0].output.body | contains("dispute")' done.json
```

## Gaps

None open.

## What proves it

> [!IMPORTANT]
> Step 2 fails when the classify step does not take the fraud branch or the run does not end Disputed. Step 3 fails when the summary loses the amount, the fields are not read as an amount, a merchant and a date, or the reply is not about the dispute.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services, a scripted AI-step model and the workflow worker; no real model is called |
| Replaces | the old `uc-262` page and its ui script (moved as it was); the api script in agents-service/scripts stays for the api layer |
