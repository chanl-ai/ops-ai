# Fork, wait and fan out in a workflow

Status: draft. In this example, a builder at a bank's levy desk publishes workflows that fork into two checks and join them, wait for a time or a date, remind a person about a review nobody decided, and open one case workflow per person on a list. It assumes a builder and an approver in one team, and the stack's own worker.

| Use case | |
|---|---|
| Id | `uc-400` |
| Area | Workflows |
| Runs | api, Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-400` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | Two branches meet at a Join and the step after it runs once; a skipped branch reads null; a plain meeting step is warned | api, sdk, cli | 1-2 (api 1-4) | 2 |
| S2 | A Wait goes on after its time or date, and a value that is not a date leaves by error; a review left waiting is reminded until decided | api, sdk, cli | 3 (api 5-9) | 3 |
| S3 | A Start workflow step opens one live child per item, in order and once; a test run's children are test runs | api, sdk, cli | 4 (api 10-14) | 4 |
| S4 | The same runs read from their console pages, and Priya decides the review in Human Tasks | ui | 1-13 | 2 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the workflows | Builder | the `builder` profile |
| Maya Okafor, who decides the review | Approver | the `approver` profile |
| Priya Shah, who decides it in the console | Team admin | the console login |

## Before you start

The api layer signs in on the stack `make up` started and makes its own workflows (names carry a random tag), which it archives at the end. The ui layer starts its own stack on the scripted model with platform sign-in. The worker runs every workflow; the reminder interval is set to about two seconds. No model is called.

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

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

### 1. Two checks meet at a Join

```python tab="Python" tab-group="language"
# A Join waits for both branches, so the step after it runs once and sees each branch by the step it came from.
SET = "type: ops.data.set, typeVersion: 1"
builder.workflows.apply(f"""
schemaVersion: 2
id: levy_checks
name: Levy checks
nodes:
- {{id: start, type: ops.trigger.request, typeVersion: 1, name: Levy received}}
- {{id: limits, {SET}, name: Check limits, parameters: {{values: {{withinLimit: true}}}}}}
- {{id: screen, {SET}, name: Screen the payee, parameters: {{values: {{clear: true}}}}}}
- {{id: meet, type: ops.flow.join, typeVersion: 1, name: Join}}
- {{id: decide, {SET}, name: Decide, parameters: {{values: {{both: "$.nodes.meet.out"}}}}}}
- {{id: done, type: ops.flow.end, typeVersion: 1, name: Decided, parameters: {{outcome: decided}}}}
connections:
- {{from: {{node: start, port: payload}}, to: {{node: limits, port: in}}}}
- {{from: {{node: start, port: payload}}, to: {{node: screen, port: in}}}}
- {{from: {{node: limits, port: out}}, to: {{node: meet, port: in}}}}
- {{from: {{node: screen, port: out}}, to: {{node: meet, port: in}}}}
- {{from: {{node: meet, port: out}}, to: {{node: decide, port: in}}}}
- {{from: {{node: decide, port: out}}, to: {{node: done, port: in}}}}
""")
builder.workflows.publish("levy_checks")
run = builder.workflows.run("levy_checks", input={"amount": 900}, mode="live", wait=True)
steps = builder.workflows.trace(run["id"])["steps"]
decided = [s for s in steps if s["nodeId"] == "decide"]
assert run["status"] == "succeeded" and len(decided) == 1
assert decided[0]["output"]["both"] == {"limits": {"withinLimit": True}, "screen": {"clear": True}}
```

```ts tab="TypeScript"
// A Join waits for both branches, so the step after it runs once and sees each branch by the step it came from.
const set = (id: string, name: string, values: object) => node(id, 'ops.data.set', name, { values });
await builder.workflows.apply({
  schemaVersion: 2,
  id: 'levy_checks',
  name: 'Levy checks',
  nodes: [
    node('start', 'ops.trigger.request', 'Levy received'),
    set('limits', 'Check limits', { withinLimit: true }),
    set('screen', 'Screen the payee', { clear: true }),
    node('meet', 'ops.flow.join', 'Join'),
    set('decide', 'Decide', { both: '$.nodes.meet.out' }),
    node('done', 'ops.flow.end', 'Decided', { outcome: 'decided' }),
  ],
  connections: [
    link('start', 'payload', 'limits'), link('start', 'payload', 'screen'), link('limits', 'out', 'meet'),
    link('screen', 'out', 'meet'), link('meet', 'out', 'decide'), link('decide', 'out', 'done'),
  ],
});
await builder.workflows.publish('levy_checks');
const run = await builder.workflows.run('levy_checks', { input: { amount: 900 }, mode: 'live', wait: true });
const decided = (await builder.workflows.trace(run.id)).steps.filter((s: any) => s.nodeId === 'decide');
assert.equal(run.status, 'succeeded');
assert.equal(decided.length, 1);
assert.deepEqual(decided[0].output.both, { limits: { withinLimit: true }, screen: { clear: true } });
```

```bash tab="CLI"
# A Join waits for both branches, so the step after it runs once and sees each branch by the step it came from.
cat > levy-checks.yaml <<'YAML'
schemaVersion: 2
id: levy_checks
name: Levy checks
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Levy received}
- {id: limits, type: ops.data.set, typeVersion: 1, name: Check limits, parameters: {values: {withinLimit: true}}}
- {id: screen, type: ops.data.set, typeVersion: 1, name: Screen the payee, parameters: {values: {clear: true}}}
- {id: meet, type: ops.flow.join, typeVersion: 1, name: Join}
- {id: decide, type: ops.data.set, typeVersion: 1, name: Decide, parameters: {values: {both: "$.nodes.meet.out"}}}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Decided, parameters: {outcome: decided}}
connections:
- {from: {node: start, port: payload}, to: {node: limits, port: in}}
- {from: {node: start, port: payload}, to: {node: screen, port: in}}
- {from: {node: limits, port: out}, to: {node: meet, port: in}}
- {from: {node: screen, port: out}, to: {node: meet, port: in}}
- {from: {node: meet, port: out}, to: {node: decide, port: in}}
- {from: {node: decide, port: out}, to: {node: done, port: in}}
YAML
echo '{"amount": 900}' > levy.json
opsai workflows --json apply levy-checks.yaml > /dev/null
opsai workflows --json publish levy_checks | jq -e '.status == "approved"'
RUN=$(opsai workflows --json run levy_checks --input levy.json --live --wait | jq -r .id)
opsai workflows trace "$RUN" --format json | jq -e '[.steps[] | select(.nodeId == "decide")] | length == 1 and (.[0].output.both | keys == ["limits", "screen"])'
```

Expected: the run succeeded and the Decide step ran once with both branches' answers.

### 2. A plain step where two branches meet runs twice

```python tab="Python" tab-group="language"
# Paired with step 1: the same fork meeting at a plain step is saved with a warning, because the step runs once per branch.
plain = f"""
schemaVersion: 2
id: levy_checks_plain
name: Levy checks without a Join
nodes:
- {{id: start, type: ops.trigger.request, typeVersion: 1, name: Levy received}}
- {{id: limits, {SET}, name: Check limits, parameters: {{values: {{withinLimit: true}}}}}}
- {{id: screen, {SET}, name: Screen the payee, parameters: {{values: {{clear: true}}}}}}
- {{id: meet, {SET}, name: Meet, parameters: {{values: {{met: true}}}}}}
- {{id: done, type: ops.flow.end, typeVersion: 1, name: Decided, parameters: {{outcome: decided}}}}
connections:
- {{from: {{node: start, port: payload}}, to: {{node: limits, port: in}}}}
- {{from: {{node: start, port: payload}}, to: {{node: screen, port: in}}}}
- {{from: {{node: limits, port: out}}, to: {{node: meet, port: in}}}}
- {{from: {{node: screen, port: out}}, to: {{node: meet, port: in}}}}
- {{from: {{node: meet, port: out}}, to: {{node: done, port: in}}}}
"""
warned = builder.workflows.validate(plain).warnings
assert any("once per branch" in w["message"] for w in warned)
```

```ts tab="TypeScript"
// Paired with step 1: the same fork meeting at a plain step is saved with a warning, because the step runs once per branch.
const plain = await builder.workflows.validate({
  schemaVersion: 2,
  id: 'levy_checks_plain',
  name: 'Levy checks without a Join',
  nodes: [
    node('start', 'ops.trigger.request', 'Levy received'),
    set('limits', 'Check limits', { withinLimit: true }),
    set('screen', 'Screen the payee', { clear: true }),
    set('meet', 'Meet', { met: true }),
    node('done', 'ops.flow.end', 'Decided', { outcome: 'decided' }),
  ],
  connections: [link('start', 'payload', 'limits'), link('start', 'payload', 'screen'), link('limits', 'out', 'meet'), link('screen', 'out', 'meet'), link('meet', 'out', 'done')],
});
assert.ok(plain.checks.some((c: any) => c.level === 'warning' && c.message.includes('once per branch')));
```

```bash tab="CLI"
# Paired with step 1: the same fork meeting at a plain step is saved with a warning, because the step runs once per branch.
cat > plain.yaml <<'YAML'
schemaVersion: 2
id: levy_checks_plain
name: Levy checks without a Join
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Levy received}
- {id: limits, type: ops.data.set, typeVersion: 1, name: Check limits, parameters: {values: {withinLimit: true}}}
- {id: screen, type: ops.data.set, typeVersion: 1, name: Screen the payee, parameters: {values: {clear: true}}}
- {id: meet, type: ops.data.set, typeVersion: 1, name: Meet, parameters: {values: {met: true}}}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Decided, parameters: {outcome: decided}}
connections:
- {from: {node: start, port: payload}, to: {node: limits, port: in}}
- {from: {node: start, port: payload}, to: {node: screen, port: in}}
- {from: {node: limits, port: out}, to: {node: meet, port: in}}
- {from: {node: screen, port: out}, to: {node: meet, port: in}}
- {from: {node: meet, port: out}, to: {node: done, port: in}}
YAML
opsai workflows --json validate plain.yaml | jq -e 'any(.checks[]; .level == "warning" and (.message | contains("once per branch")))'
```

Expected: a warning that the meeting step runs once per branch.

### 3. A Wait goes on after its time

```python tab="Python" tab-group="language"
# The run reads waiting while the clock runs and goes on by itself once the two seconds have passed.
builder.workflows.apply("""
schemaVersion: 2
id: levy_pause
name: Pause two seconds
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Start}
- {id: pause, type: ops.flow.wait, typeVersion: 1, name: Pause, parameters: {seconds: 2}}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Done, parameters: {outcome: done}}
connections:
- {from: {node: start, port: payload}, to: {node: pause, port: in}}
- {from: {node: pause, port: out}, to: {node: done, port: in}}
""")
builder.workflows.publish("levy_pause")
started = builder.runs.start("levy_pause", input={}, mode="live")
finished = builder.runs.wait(started["runId"], interval=0.5)
while finished["status"] == "waiting":
    finished = builder.runs.wait(started["runId"], interval=0.5)
assert finished["outcome"] == "done"
```

```ts tab="TypeScript"
// The run reads waiting while the clock runs and goes on by itself once the two seconds have passed.
await builder.workflows.apply({
  schemaVersion: 2,
  id: 'levy_pause',
  name: 'Pause two seconds',
  nodes: [node('start', 'ops.trigger.request', 'Start'), node('pause', 'ops.flow.wait', 'Pause', { seconds: 2 }), node('done', 'ops.flow.end', 'Done', { outcome: 'done' })],
  connections: [link('start', 'payload', 'pause'), link('pause', 'out', 'done')],
});
await builder.workflows.publish('levy_pause');
const started = await builder.runs.start('levy_pause', { input: {}, mode: 'live' });
let finished = await builder.runs.wait(started.runId);
while (finished.status === 'waiting') finished = await builder.runs.wait(started.runId);
assert.equal(finished.outcome, 'done');
```

```bash tab="CLI"
# The run goes on by itself once the two seconds have passed; no one decides it.
cat > levy-pause.yaml <<'YAML'
schemaVersion: 2
id: levy_pause
name: Pause two seconds
nodes:
- {id: start, type: ops.trigger.request, typeVersion: 1, name: Start}
- {id: pause, type: ops.flow.wait, typeVersion: 1, name: Pause, parameters: {seconds: 2}}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Done, parameters: {outcome: done}}
connections:
- {from: {node: start, port: payload}, to: {node: pause, port: in}}
- {from: {node: pause, port: out}, to: {node: done, port: in}}
YAML
opsai workflows --json apply levy-pause.yaml > /dev/null
opsai workflows --json publish levy_pause > /dev/null
RUN=$(opsai runs start levy_pause --live --json | jq -r .runId)
for _ in $(seq 20); do
  opsai runs show "$RUN" --json | jq -e '.status == "succeeded"' > /dev/null && break
  sleep 1
done
opsai runs show "$RUN" --json | jq -e '.outcome == "done"'
```

Expected: the run ends with the outcome `done`.

### 4. One case workflow opens per person on a list

```python tab="Python" tab-group="language"
# The intake opens one live child per person, in order and once, so a list of three is three cases.
builder.workflows.apply("""
schemaVersion: 2
id: levy_case
name: Levy case
nodes:
- {id: in, type: ops.trigger.request, typeVersion: 1, name: Request}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Open, parameters: {outcome: open}}
connections:
- {from: {node: in, port: payload}, to: {node: done, port: in}}
""")
builder.workflows.apply("""
schemaVersion: 2
id: levy_intake
name: Levy intake
nodes:
- {id: in, type: ops.trigger.request, typeVersion: 1, name: Request}
- {id: open, type: ops.action.workflow, typeVersion: 1, name: Open a case per person, parameters: {workflow: levy_case, forEach: "$.input.persons", input: {name: "$.item.name", position: "$.index"}}}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Cases opened, parameters: {outcome: cases_opened}}
- {id: failed, type: ops.flow.end, typeVersion: 1, name: Not opened, parameters: {outcome: not_opened}}
connections:
- {from: {node: in, port: payload}, to: {node: open, port: in}}
- {from: {node: open, port: started}, to: {node: done, port: in}}
- {from: {node: open, port: error}, to: {node: failed, port: in}}
""")
for wid in ("levy_case", "levy_intake"):
    builder.workflows.publish(wid)
persons = [{"name": "Ana Silva"}, {"name": "Bo Chen"}, {"name": "Cy Okafor"}]
parent = builder.workflows.run("levy_intake", input={"persons": persons}, mode="live", wait=True)
children = sorted((r for r in builder.runs.list(workflow_id="levy_case") if r["createdBy"] == f"run:{parent['id']}"), key=lambda r: r["input"]["position"])
assert parent["outcome"] == "cases_opened"
assert [c["input"]["name"] for c in children] == ["Ana Silva", "Bo Chen", "Cy Okafor"]
```

```ts tab="TypeScript"
// The intake opens one live child per person, in order and once, so a list of three is three cases.
await builder.workflows.apply({
  schemaVersion: 2,
  id: 'levy_case',
  name: 'Levy case',
  nodes: [node('in', 'ops.trigger.request', 'Request'), node('done', 'ops.flow.end', 'Open', { outcome: 'open' })],
  connections: [link('in', 'payload', 'done')],
});
await builder.workflows.apply({
  schemaVersion: 2,
  id: 'levy_intake',
  name: 'Levy intake',
  nodes: [
    node('in', 'ops.trigger.request', 'Request'),
    node('open', 'ops.action.workflow', 'Open a case per person', { workflow: 'levy_case', forEach: '$.input.persons', input: { name: '$.item.name', position: '$.index' } }),
    node('done', 'ops.flow.end', 'Cases opened', { outcome: 'cases_opened' }),
    node('failed', 'ops.flow.end', 'Not opened', { outcome: 'not_opened' }),
  ],
  connections: [link('in', 'payload', 'open'), link('open', 'started', 'done'), link('open', 'error', 'failed')],
});
for (const id of ['levy_case', 'levy_intake']) await builder.workflows.publish(id);
const persons = [{ name: 'Ana Silva' }, { name: 'Bo Chen' }, { name: 'Cy Okafor' }];
const parent = await builder.workflows.run('levy_intake', { input: { persons }, mode: 'live', wait: true });
const children = (await Array.fromAsync(builder.runs.list({ workflowId: 'levy_case' })))
  .filter((r: any) => r.createdBy === `run:${parent.id}`)
  .sort((a: any, b: any) => a.input.position - b.input.position);
assert.equal(parent.outcome, 'cases_opened');
assert.deepEqual(children.map((c: any) => c.input.name), ['Ana Silva', 'Bo Chen', 'Cy Okafor']);
```

```bash tab="CLI"
# The intake opens one live child per person, in order and once, so a list of three is three cases.
cat > levy-case.yaml <<'YAML'
schemaVersion: 2
id: levy_case
name: Levy case
nodes:
- {id: in, type: ops.trigger.request, typeVersion: 1, name: Request}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Open, parameters: {outcome: open}}
connections:
- {from: {node: in, port: payload}, to: {node: done, port: in}}
YAML
cat > levy-intake.yaml <<'YAML'
schemaVersion: 2
id: levy_intake
name: Levy intake
nodes:
- {id: in, type: ops.trigger.request, typeVersion: 1, name: Request}
- {id: open, type: ops.action.workflow, typeVersion: 1, name: Open a case per person, parameters: {workflow: levy_case, forEach: "$.input.persons", input: {name: "$.item.name", position: "$.index"}}}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Cases opened, parameters: {outcome: cases_opened}}
- {id: failed, type: ops.flow.end, typeVersion: 1, name: Not opened, parameters: {outcome: not_opened}}
connections:
- {from: {node: in, port: payload}, to: {node: open, port: in}}
- {from: {node: open, port: started}, to: {node: done, port: in}}
- {from: {node: open, port: error}, to: {node: failed, port: in}}
YAML
echo '{"persons": [{"name": "Ana Silva"}, {"name": "Bo Chen"}, {"name": "Cy Okafor"}]}' > persons.json
for f in levy-case levy-intake; do opsai workflows --json apply $f.yaml > /dev/null; done
for id in levy_case levy_intake; do opsai workflows --json publish $id > /dev/null; done
PARENT=$(opsai workflows --json run levy_intake --input persons.json --live --wait | jq -r .id)
opsai runs list --workflow levy_case --json | jq -e --arg p "run:$PARENT" '[.[] | select(.createdBy == $p)] | length == 3'
```

Expected: the intake succeeded with `cases_opened` and three child runs, one per person, in order.

## Gaps

None open.

## What proves it

> [!IMPORTANT]
> Step 1 fails when the step after a Join runs more than once or without both branches' answers. Step 3 fails when a timed Wait does not go on by itself, and step 4 fails when the intake does not open one child per person. The api checks 8 (a review left waiting is reminded) and 11 hold the longer paths.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no model is called |
| Replaces | uc-403 and uc-209, and the old uc-400 page and scripts |
