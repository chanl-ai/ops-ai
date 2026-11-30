# Read a document in a workflow

Status: draft. In this example, a builder at a bank reads any document as full text or proposed fields, shares a workflow as a form, runs it once per row of a CSV and builds a two-source workflow from a description. It assumes a signed-in builder; the console steps use the demo's documents, the SDK and CLI steps run a customer check once per CSV row on a workflow of their own.

| Use case | |
|---|---|
| Id | `uc-568` |
| Area | Workflows |
| Runs | api, Python, TypeScript, CLI; console steps in `ui.mjs`; the api script is still in agents-service/scripts |
| Run it | `make usecase-test UC=uc-568` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder reads a 12-page document as full text or proposed fields, shares a workflow as a form, runs one per row of a CSV and sees the failed rows | ui | 31-41 | 31, 33, 36, 39, 40 |
| S2 | A developer runs a workflow once per row of an uploaded CSV, dry run first, and reads which rows failed | sdk, cli | 1-3 | 2, 3 |
| S3 | A developer describes a workflow, draws it with the builder skill, creates it on the local profile, test-runs it to Human review and is refused a create on any other profile | cli, sdk | 4-7 | 4, 5, 6, 7 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the workflows | Builder | the `builder` profile |

## Before you start

The ui layer starts its own stack on the scripted model with platform sign-in and signs in on the login page. The Python, TypeScript and CLI steps sign in as the builder profile on the stack the page starts and make their own workflow and file. Reading a document and sharing a form are covered by the console steps and the api script; the builder skill's steps (4 to 7) run in the CLI tab and, where the SDK can do the same, in the Python and TypeScript tabs; see Gaps. No real model is called.

```python tab="Python" tab-group="language"
import time
from ops_ai import NotFound, OpsAI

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
CSV = b"customerId,status,notes\nCUS-5001,ok,renewal\nCUS-5002,ok,new\nCUS-5003,bad,duplicate\nCUS-5004,ok,renewal\n"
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
const CSV = 'customerId,status,notes\nCUS-5001,ok,renewal\nCUS-5002,ok,new\nCUS-5003,bad,duplicate\nCUS-5004,ok,renewal\n';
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
printf 'customerId,status,notes\nCUS-5001,ok,renewal\nCUS-5002,ok,new\nCUS-5003,bad,duplicate\nCUS-5004,ok,renewal\n' > customers.csv
# The builder skill's script reads your saved profiles: `local` is this machine, `staging` is another team's.
jq '.profiles.local = .profiles.builder | .profiles.staging = .profiles.builder' "${OPS_CONFIG:-$HOME/.config/ops-ai/config.json}" > profiles.json
export OPS_CONFIG=$PWD/profiles.json
WF="python $(git rev-parse --show-toplevel)/scripts/wf_builder.py"
```

## Steps

### 1. The check workflow is live and the CSV is uploaded

```python tab="Python" tab-group="language"
# A batch starts one run per row, so the workflow it runs must be live before the file is chosen.
builder.workflows.apply(CHECK)
builder.workflows.publish("customer_check")
sheet = builder.upload("customers.csv", CSV, mime="text/csv", purpose="case_attachment")
assert sheet["id"].startswith("fil_")
```

```ts tab="TypeScript"
// A batch starts one run per row, so the workflow it runs must be live before the file is chosen.
await builder.workflows.apply(CHECK);
await builder.workflows.publish('customer_check');
const sheet: any = await builder.files.upload('customers.csv', new TextEncoder().encode(CSV), { mime: 'text/csv', purpose: 'case_attachment' });
assert.ok(sheet.id.startsWith('fil_'));
```

```bash tab="CLI"
# A batch starts one run per row, so the workflow it runs must be live before the file is chosen.
opsai workflows --json apply customer-check.yaml > /dev/null
opsai workflows --json publish customer_check > /dev/null
SHEET=$(opsai files upload customers.csv --purpose case_attachment --json | jq -r .id)
test "${SHEET#fil_}" != "$SHEET"
```

### 2. A dry run shows the rows and starts nothing

```python tab="Python" tab-group="language"
# The dry run is the chance to see the header mapped to the workflow's inputs before four runs start.
plan = builder.workflows.start_batch("customer_check", sheet["id"], dry_run=True)
assert plan["rows"] == 4 and "notes" in str(plan["ignored"]) and not list(builder.runs.list(workflow_id=["customer_check"]))
```

```ts tab="TypeScript"
// The dry run is the chance to see the header mapped to the workflow's inputs before four runs start.
const plan: any = await builder.workflows.startBatch('customer_check', sheet.id, { dryRun: true });
const before = await Array.fromAsync(builder.runs.list({ workflow_id: ['customer_check'] }));
assert.ok(plan.rows === 4 && JSON.stringify(plan.ignored).includes('notes') && before.length === 0);
```

```bash tab="CLI"
# The dry run is the chance to see the header mapped to the workflow's inputs before four runs start.
opsai workflows --json batch-start customer_check --file-id "$SHEET" --dry-run | jq -e '.rows == 4 and (.ignored | tostring | contains("notes"))'
opsai runs --json list --workflow customer_check | jq -e 'length == 0'
```

### 3. The batch runs one run per row and counts the failed one

```python tab="Python" tab-group="language"
# Row 3 is marked bad, so one run fails and the batch says so instead of reporting four clean rows.
batch = builder.workflows.start_batch("customer_check", sheet["id"], mode="live")
while (page := builder.raw.agents.batches_batch_page(batch["id"]))["finished"] + page["failed"] < 4:
    time.sleep(1)
assert (page["total"], page["finished"], page["failed"]) == (4, 3, 1)
assert page["rows"][0]["status"] == "failed" and page["rows"][0]["runId"]
```

```ts tab="TypeScript"
// Row 3 is marked bad, so one run fails and the batch says so instead of reporting four clean rows.
const batch: any = await builder.workflows.startBatch('customer_check', sheet.id, { mode: 'live' });
let page: any = await builder.raw.agents.batches_batch_page({ path: { batch_id: batch.id } });
while (page.finished + page.failed < 4) {
  await new Promise((r) => setTimeout(r, 1000));
  page = await builder.raw.agents.batches_batch_page({ path: { batch_id: batch.id } });
}
assert.deepEqual([page.total, page.finished, page.failed], [4, 3, 1]);
assert.ok(page.rows[0].status === 'failed' && page.rows[0].runId);
```

```bash tab="CLI"
# Row 3 is marked bad, so one run fails and the batch says so instead of reporting four clean rows.
opsai workflows --json batch-start customer_check --file-id "$SHEET" --live > /dev/null
until [ "$(opsai runs --json list --workflow customer_check | jq 'length')" = 4 ]; do sleep 1; done
sleep 3
opsai runs --json list --workflow customer_check --status failed | jq -e 'length == 1'
```

Expected: four runs, three finished and one failed.

### 4. A dry run draws the workflow, checks it and creates nothing

```python tab="Python" tab-group="language"
# The SDK checks a definition with the engine before anything is saved; it cannot draw one from a description (see Gaps).
MATCH = """
schemaVersion: 2
id: levy_bank_match
name: Match a notice to the bank
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Request, parameters: {inputSchema: {type: object, required: [account, noticeAmount, bankAmount], properties: {account: {type: string}, noticeAmount: {type: number}, bankAmount: {type: number}}}}}
- {id: notice, type: ops.data.set, typeVersion: 1, name: What the notice says, parameters: {values: {account: "$.input.account", balance: "$.input.noticeAmount"}}}
- {id: bank, type: ops.data.set, typeVersion: 1, name: What the bank holds, parameters: {values: {account: "$.input.account", balance: "$.input.bankAmount"}}}
- {id: join, type: ops.flow.join, typeVersion: 1, name: Both sources read, parameters: {waitFor: all}}
- {id: combine, type: ops.data.combine, typeVersion: 1, name: Compare the sources, parameters: {sources: [{name: bank, values: "$.nodes.bank.out"}, {name: notice, values: "$.nodes.notice.out"}], fields: [{field: balance, type: money}], onDisagreement: port}}
- {id: matched, type: ops.flow.end, typeVersion: 1, name: Matched, parameters: {outcome: matched}}
- {id: review, type: ops.flow.humanReview, typeVersion: 1, name: Settle the disagreement, parameters: {title: "The notice and the bank disagree on {$.input.account}", summary: {disagreements: "$.nodes.combine.out.conflicts"}}}
- {id: settled, type: ops.flow.end, typeVersion: 1, name: Settled, parameters: {outcome: settled}}
- {id: sent_back, type: ops.flow.end, typeVersion: 1, name: Sent back, parameters: {outcome: sent_back}}
connections:
- {from: {node: start, port: payload}, to: {node: notice, port: in}}
- {from: {node: start, port: payload}, to: {node: bank, port: in}}
- {from: {node: notice, port: out}, to: {node: join, port: in}}
- {from: {node: bank, port: out}, to: {node: join, port: in}}
- {from: {node: join, port: out}, to: {node: combine, port: in}}
- {from: {node: combine, port: out}, to: {node: matched, port: in}}
- {from: {node: combine, port: disagree}, to: {node: review, port: in}}
- {from: {node: review, port: approve}, to: {node: settled, port: in}}
- {from: {node: review, port: reject}, to: {node: sent_back, port: in}}
"""
assert builder.workflows.validate(MATCH).ok
try:
    builder.workflows.get("levy_bank_match")
    raise AssertionError("the dry run created the workflow")
except NotFound:
    pass
```

```ts tab="TypeScript"
// The SDK checks a definition with the engine before anything is saved; it cannot draw one from a description (see Gaps).
const source = (id: string, name: string, balance: string) => node(id, 'ops.data.set', name, { values: { account: '$.input.account', balance } });
const end = (id: string, name: string) => node(id, 'ops.flow.end', name, { outcome: id });
const MATCH = {
  schemaVersion: 2,
  id: 'levy_bank_match',
  name: 'Match a notice to the bank',
  nodes: [
    node('start', 'ops.trigger.request', 'Request', { inputSchema: { type: 'object', required: ['account', 'noticeAmount', 'bankAmount'], properties: { account: { type: 'string' }, noticeAmount: { type: 'number' }, bankAmount: { type: 'number' } } } }),
    source('notice', 'What the notice says', '$.input.noticeAmount'),
    source('bank', 'What the bank holds', '$.input.bankAmount'),
    node('join', 'ops.flow.join', 'Both sources read', { waitFor: 'all' }),
    node('combine', 'ops.data.combine', 'Compare the sources', { sources: [{ name: 'bank', values: '$.nodes.bank.out' }, { name: 'notice', values: '$.nodes.notice.out' }], fields: [{ field: 'balance', type: 'money' }], onDisagreement: 'port' }),
    end('matched', 'Matched'),
    node('review', 'ops.flow.humanReview', 'Settle the disagreement', { title: 'The notice and the bank disagree on {$.input.account}', summary: { disagreements: '$.nodes.combine.out.conflicts' } }),
    end('settled', 'Settled'),
    end('sent_back', 'Sent back'),
  ],
  connections: [wire('start', 'payload', 'notice'), wire('start', 'payload', 'bank'), wire('notice', 'out', 'join'), wire('bank', 'out', 'join'), wire('join', 'out', 'combine'), wire('combine', 'out', 'matched'), wire('combine', 'disagree', 'review'), wire('review', 'approve', 'settled'), wire('review', 'reject', 'sent_back')],
};
assert.ok((await builder.workflows.validate(MATCH)).ok);
await assert.rejects(builder.workflows.getDefinition('levy_bank_match'));
```

```bash tab="CLI"
# The dry run draws the workflow from the closest example, has the engine check it and creates nothing.
echo '{"id": "levy_bank_match", "goal": "read a levy notice and the bank account, merge them, and send disagreements to a person", "example": "two_source_match"}' > goal.json
$WF create --file goal.json --profile local | tee dry.txt
jq -e '[.nodes[].type] | contains(["ops.flow.join", "ops.data.combine", "ops.flow.humanReview"])' workflows/levy_bank_match.json
$WF validate --file workflows/levy_bank_match.json --profile local | grep -q '^Valid'
grep -q 'disagree' dry.txt
if opsai workflows --json export levy_bank_match > /dev/null 2>&1; then false; fi
```

### 5. Creating on the local profile needs no question

```python tab="Python" tab-group="language"
# Only this step changes the team's workflows, and only after the dry run showed what it would create.
made = builder.workflows.apply(MATCH)
assert made["workflowId"] == "levy_bank_match" and builder.workflows.get("levy_bank_match")
```

```ts tab="TypeScript"
// Only this step changes the team's workflows, and only after the dry run showed what it would create.
const made: any = await builder.workflows.apply(MATCH);
assert.ok(made.workflowId === 'levy_bank_match' && (await builder.workflows.getDefinition('levy_bank_match')));
```

```bash tab="CLI"
# Only this step changes the team's workflows, and only after the dry run showed what it would create.
$WF create --file workflows/levy_bank_match.json --create --profile local
opsai workflows --json export levy_bank_match > /dev/null
```

### 6. A test run where the sources disagree stops at Human review

```python tab="Python" tab-group="language"
# A disagreement between the notice and the bank must reach a person with the field shown, never pass quietly.
started = builder.runs.start("levy_bank_match", input={"account": "CHK-0091", "noticeAmount": 1284.50, "bankAmount": 1248.50}, mode="test")
run = builder.runs.wait(started["runId"])
steps = builder.raw.agents.workflows_get_engine_run(started["runId"])["steps"]
conflicts = [c for s in steps if isinstance(s.get("output"), dict) for c in s["output"].get("conflicts") or []]
assert run["status"] == "waiting" and [c["field"] for c in conflicts] == ["balance"]
```

```ts tab="TypeScript"
// A disagreement between the notice and the bank must reach a person with the field shown, never pass quietly.
const started: any = await builder.runs.start('levy_bank_match', { input: { account: 'CHK-0091', noticeAmount: 1284.5, bankAmount: 1248.5 }, mode: 'test' });
const waiting: any = await builder.runs.wait(started.runId);
const read: any = await builder.raw.agents.workflows_get_engine_run({ path: { run_id: started.runId } });
const conflicts = read.steps.flatMap((s: any) => (s.output && typeof s.output === 'object' ? s.output.conflicts ?? [] : []));
assert.ok(waiting.status === 'waiting' && conflicts.map((c: any) => c.field).join() === 'balance');
```

```bash tab="CLI"
# A disagreement between the notice and the bank must reach a person with the field shown, never pass quietly.
$WF run levy_bank_match --input account=CHK-0091 --input noticeAmount=1284.5 --input bankAmount=1248.5 --wait --profile local | tee run.txt
grep -q 'Waiting at Human review: The notice and the bank disagree' run.txt
grep -q 'Disagreement: balance (bank 1248.5, notice 1284.5)' run.txt
```

### 7. Any other profile has to type the workflow id back

```python tab="Python" tab-group="language"
# The SDK acts on the profile it is given and asks nothing, so the guard is the builder skill's (see Gaps).
assert builder.workflows.get("levy_bank_match")
```

```ts tab="TypeScript"
// The SDK acts on the profile it is given and asks nothing, so the guard is the builder skill's (see Gaps).
assert.ok(await builder.workflows.getDefinition('levy_bank_match'));
```

```bash tab="CLI"
# A wrong profile must not create by mistake, so the script wants the id typed back and creates on nothing else.
sed 's/levy_bank_match/levy_bank_match_staging/' workflows/levy_bank_match.json > staging.json
if echo yes | $WF create --file staging.json --create --profile staging > refused.txt 2>&1; then false; fi
grep -q levy_bank_match_staging refused.txt
if opsai workflows --json export levy_bank_match_staging > /dev/null 2>&1; then false; fi
```

Expected: a definition checked and created only when asked, a test run waiting at Human review with the balance disagreement shown, and a create on a staging profile refused.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Read a document as full text or proposed fields from the SDK and CLI (card: bugs-workflows) | not a step here | Python, TypeScript, CLI | No `documents` noun or `opsai` verb reads a file, and the page's stack does not start the documents service, so the console steps and the api script hold it | `sdk/python/src/ops_ai/_cli/common.py:57` |
| Share a form from the CLI (card: bugs-workflows) | not a step here | CLI | `opsai workflows form` is planned; the console steps and the api script hold it | `sdk/python/src/ops_ai/_cli/workflows.py:104` |
| Draw a workflow from a description and guard a create on a non-local profile with an `opsai` verb (card: bugs-workflows) | 4-7 | CLI | The builder is the skill's script, `scripts/wf_builder.py`, not an `opsai` command; the CLI steps run it | `scripts/wf_builder.py:184` |
| Draw a workflow from a description in the SDK (card: bugs-workflows) | 4 | Python, TypeScript | The SDK validates a definition but has no call that adapts a seeded example, so its tabs validate the definition they hold | `sdk/python/src/ops_ai/_workflows.py:169` |
| Ask for the workflow id back before creating on another profile in the SDK (card: bugs-workflows) | 7 | Python, TypeScript | The SDK acts on the profile it is given and has no guard, so the tabs only check the workflow made in step 5 is still there | `sdk/python/src/ops_ai/_workflows.py:181` |
| Read a batch's counts from the CLI (card: bugs-workflows) | 3 | CLI | No `opsai` verb shows a batch page, so the CLI tab counts the runs instead | `sdk/python/src/ops_ai/_cli/workflows.py:68` |

## What proves it

> [!IMPORTANT]
> Each numbered check in ui.mjs fails when its part breaks; the first check of each file proves the setup the rest depend on. In the SDK and CLI tabs, step 2 fails when a dry run starts a run or miscounts the rows, step 3 fails when the batch does not make one run per row or hides the failed row, step 4 fails when the dry run writes an invalid definition or creates it, step 5 fails when `--create` does not create it, step 6 fails when the disagreement does not reach Human review with the balance shown, and step 7 fails when a staging profile creates without the id typed back.

## Details

| | |
|---|---|
| Services the run starts | platform, agents and files services and the workflow worker; no real model is called |
| Replaces | the old `uc-568` page and its ui script (moved as it was); the api script in agents-service/scripts stays for the api layer. The old cli script (agents-service/scripts/test-uc-568-cli.py, steps 21-24) moved into the page's CLI steps 4 to 7 |
