# Edit a workflow that saves itself and compare its versions

Status: draft. In this example, a builder at an insurer edits a claim intake workflow whose changes save themselves without making a version, is refused when a team admin saved a newer copy first, reads what changed and publishes the working copy in one call. It assumes a signed-in builder and a team admin; the console steps use the demo's workflows, the SDK and CLI steps make their own.

| Use case | |
|---|---|
| Id | `uc-761` |
| Area | Workflows |
| Runs | Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-761` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A person edits in the console: the change saves itself, a broken step still saves, publish lists the problem, Versions compares two versions and Reload shows the newest copy | ui | 1-12 | 2, 5, 6, 9, 12 |
| S2 | A developer saves a working copy with no new version, is refused on an older copy, reads the diff and publishes the copy in one call | sdk, cli | 1-3 | 1, 2, 3 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who edits the workflow | Builder | the `builder` profile |
| Priya Shah, who saves a newer copy first | Team admin | the `admin` profile |

## Before you start

The ui layer starts its own stack on the scripted model with platform sign-in and signs in on the login page. The Python, TypeScript and CLI steps sign in as the saved profiles on the stack `make up` started and make their own workflow. No real model is called.

```python tab="Python" tab-group="language"
import copy
from ops_ai import OpsAI
from ops_ai.errors import OpsError

builder = OpsAI(profile="builder")
admin = OpsAI(profile="admin")
CLAIM = {
    "schemaVersion": 2,
    "id": "claim_intake",
    "name": "Claim intake",
    "nodes": [
        {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "name": "Claim filed", "parameters": {}},
        {"id": "fields", "type": "ops.data.set", "typeVersion": 1, "name": "Claim", "parameters": {"values": {"policy": "$.input.policy"}}},
        {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "name": "Done", "parameters": {"outcome": "ok"}},
    ],
    "connections": [
        {"from": {"node": "start", "port": "payload"}, "to": {"node": "fields", "port": "in"}},
        {"from": {"node": "fields", "port": "out"}, "to": {"node": "done", "port": "in"}},
    ],
}
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const builder = new OpsAI({ profile: 'builder' });
const admin = new OpsAI({ profile: 'admin' });
const node = (id: string, type: string, name: string, parameters: object = {}) => ({ id, type, typeVersion: 1, name, parameters });
const link = (from: string, fromPort: string, to: string) => ({ from: { node: from, port: fromPort }, to: { node: to, port: 'in' } });
const claim = (values: object) => ({
  schemaVersion: 2,
  id: 'claim_intake',
  name: 'Claim intake',
  nodes: [node('start', 'ops.trigger.request', 'Claim filed'), node('fields', 'ops.data.set', 'Claim', { values }), node('done', 'ops.flow.end', 'Done', { outcome: 'ok' })],
  connections: [link('start', 'payload', 'fields'), link('fields', 'out', 'done')],
});
const versions = async () => ((await builder.workflows.getDefinition('claim_intake')) as any).versions.length;
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
cat > claim-intake.json <<'JSON'
{"schemaVersion": 2, "id": "claim_intake", "name": "Claim intake",
 "nodes": [
  {"id": "start", "type": "ops.trigger.request", "typeVersion": 1, "name": "Claim filed", "parameters": {}},
  {"id": "fields", "type": "ops.data.set", "typeVersion": 1, "name": "Claim", "parameters": {"values": {"policy": "$.input.policy"}}},
  {"id": "done", "type": "ops.flow.end", "typeVersion": 1, "name": "Done", "parameters": {"outcome": "ok"}}],
 "connections": [
  {"from": {"node": "start", "port": "payload"}, "to": {"node": "fields", "port": "in"}},
  {"from": {"node": "fields", "port": "out"}, "to": {"node": "done", "port": "in"}}]}
JSON
```

## Steps

### 1. A change saves itself and makes no version

```python tab="Python" tab-group="language"
# Saving the working copy is not publishing, so a builder can keep typing without making a version per keystroke.
builder.workflows.apply(CLAIM)
builder.workflows.publish("claim_intake", note="First.")
older = builder.workflows.get_definition("claim_intake")["saveBase"]
edited = copy.deepcopy(CLAIM)
edited["nodes"][1]["parameters"]["values"] = {"policy": "$.input.policy", "claimant": "$.input.name"}
saved = builder.workflows.save_working_copy("claim_intake", edited)
assert len(builder.workflows.get_definition("claim_intake")["versions"]) == 1 and saved["workingCopy"]["checks"] == []
```

```ts tab="TypeScript"
// Saving the working copy is not publishing, so a builder can keep typing without making a version per keystroke.
await builder.workflows.apply(claim({ policy: '$.input.policy' }));
await builder.workflows.publish('claim_intake', 'First.');
const older = ((await builder.workflows.getDefinition('claim_intake')) as any).saveBase;
const saved: any = await builder.workflows.saveWorkingCopy('claim_intake', claim({ policy: '$.input.policy', claimant: '$.input.name' }));
assert.ok((await versions()) === 1 && saved.workingCopy.checks.length === 0);
```

```bash tab="CLI"
# Saving the working copy is not publishing, so a builder can keep typing without making a version per keystroke.
opsai workflows --json apply claim-intake.json > /dev/null
opsai workflows --json publish claim_intake --note "First." > /dev/null
jq '.nodes[1].parameters.values.claimant = "$.input.name"' claim-intake.json > claim-intake-edited.json
opsai workflows --json save-copy claim_intake claim-intake-edited.json | jq -e '.workingCopy.checks == []'
opsai workflows --json list --search claim_intake | jq -e '.[0].version == 1'
```

Expected: the workflow is still at version 1.

### 2. A save made on an older copy is refused

```python tab="Python" tab-group="language"
# Priya saved first, so James's older copy would overwrite her work; the refusal names the clash instead of losing a change.
try:
    admin.workflows.save_working_copy("claim_intake", CLAIM, base=older)
    refused = None
except OpsError as e:
    refused = e.code
assert refused == "stale_base"
```

```ts tab="TypeScript"
// Priya saved first, so James's older copy would overwrite her work; the refusal names the clash instead of losing a change.
const refused = await admin.workflows.saveWorkingCopy('claim_intake', claim({ policy: '$.input.policy' }), older).then(() => 'saved', (e: any) => e.code);
assert.equal(refused, 'stale_base');
```

```bash tab="CLI"
# The command line saves onto the newest copy it reads, so Priya's save is accepted; a refusal needs the base option in Gaps.
OPS_PROFILE=admin opsai workflows --json save-copy claim_intake claim-intake-edited.json | jq -e '.workingCopy.checks == []'
```

### 3. Read what changed and publish the working copy in one call

```python tab="Python" tab-group="language"
# The diff and preview are what the console shows before Publish, so a developer sees the same change and blockers.
diff = builder.workflows.diff("claim_intake")
preview = builder.workflows.publish_preview("claim_intake")
builder.workflows.publish("claim_intake", note="Second.", working_copy=True)
assert [s["id"] for s in diff["changed"]] == ["fields"] and preview["blockers"] == []
assert len(builder.workflows.get_definition("claim_intake")["versions"]) == 2
```

```ts tab="TypeScript"
// The diff and preview are what the console shows before Publish, so a developer sees the same change and blockers.
const diff: any = await builder.workflows.diff('claim_intake');
const preview: any = await builder.workflows.publishPreview('claim_intake');
await builder.workflows.publish('claim_intake', 'Second.', true);
assert.ok(diff.changed.map((s: any) => s.id).join() === 'fields' && preview.blockers.length === 0);
assert.equal(await versions(), 2);
```

```bash tab="CLI"
# The diff and preview are what the console shows before Publish, so a developer sees the same change and blockers.
opsai workflows --json diff claim_intake | jq -e '[.changed[].id] == ["fields"]'
opsai workflows --json publish claim_intake --note "Second." --working-copy > /dev/null
opsai workflows export claim_intake --format json | jq -e '.nodes[1].parameters.values | has("claimant")'
```

Expected: version 2 is live and holds the claimant field.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Save a copy on an older base from the command line (card: bugs-workflows) | 2 | CLI | `opsai workflows save-copy` always reads the newest copy first and has no base option, so the CLI tab shows the save accepted instead of refused | `sdk/python/src/ops_ai/_cli/workflows.py:68` |

## What proves it

> [!IMPORTANT]
> Step 1 fails when a working copy save makes a version or the live copy changes before publish. Step 2 fails when an older base is accepted instead of refused as `stale_base`. Step 3 fails when the diff misses the changed step or one call does not make version 2.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no real model is called |
| Replaces | the old `uc-761` page and its ui script (moved as it was); the old sdk and cli scripts in console/scripts are folded into steps 1 to 3 |
