# Start a workflow on a schedule

Status: draft. In this example we will give a morning report workflow for a retail bank a schedule, read the rule back in words with its next runs, be refused a rule that runs too often, and clear it. It assumes a builder and a workflow with a Schedule trigger that is live.

| Use case | |
|---|---|
| Id | `uc-workflows-1` |
| Area | Workflows |
| Runs | api, Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-workflows-1` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A schedule rule is previewed, saved and shown in the same words, and refused under the floor | api, sdk, cli | 1-3 | 3 |
| S2 | A caller's tick starts one run with the tick's day, the same key starts none, another key starts another, a tick due in an hour waits, and a tick without its day is refused | api | 4 | 4 |
| S3 | A builder sets, changes, pauses and clears the schedule on the trigger's sheet and reads the rule in words with its next runs; a member reads it and cannot change it; an agent is scheduled from its Channels tab | ui | 5 | 20 to 34 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who owns the morning report | Builder | the `builder` profile |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import BadRequest
import pytest

ops = OpsAI(profile="builder")
REPORT = """
schemaVersion: 2
id: morning_report
name: Morning report
nodes:
- {id: start, type: ops.trigger.schedule, typeVersion: 1, name: Due}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Ticked, parameters: {outcome: ticked}}
connections:
- {from: {node: start, port: payload}, to: {node: done, port: in}}
"""
RULE = {"kind": "every", "every": 15, "unit": "minutes", "start": "07:00", "tz": "Europe/London"}
ops.workflows.apply(REPORT)
ops.workflows.publish("morning_report", note="First release")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = new OpsAI({ profile: 'builder' });
const report = {
  schemaVersion: 2,
  id: 'morning_report',
  name: 'Morning report',
  nodes: [
    { id: 'start', type: 'ops.trigger.schedule', typeVersion: 1, name: 'Due', parameters: {} },
    { id: 'done', type: 'ops.flow.end', typeVersion: 1, name: 'Ticked', parameters: { outcome: 'ticked' } },
  ],
  connections: [{ from: { node: 'start', port: 'payload' }, to: { node: 'done', port: 'in' } }],
};
const rule = { kind: 'every', every: 15, unit: 'minutes', start: '07:00', tz: 'Europe/London' };
await ops.workflows.apply(report);
await ops.workflows.publish('morning_report', 'First release');
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
cat > morning-report.yaml <<'YAML'
schemaVersion: 2
id: morning_report
name: Morning report
nodes:
- {id: start, type: ops.trigger.schedule, typeVersion: 1, name: Due}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Ticked, parameters: {outcome: ticked}}
connections:
- {from: {node: start, port: payload}, to: {node: done, port: in}}
YAML
opsai workflows apply morning-report.yaml > /dev/null
opsai workflows publish morning_report --note "First release" > /dev/null
RULE=(--kind every --set every=15 --set unit=minutes --set start=07:00 --set tz=Europe/London)
```

## Steps

### 1. Read a rule in words before saving it

```python tab="Python" tab-group="language"
# The preview writes nothing; it shows the words and the next three runs, so the rule is read before it is trusted.
preview = ops.workflows.schedules.preview(**RULE)
assert preview["words"] == "Every 15 minutes from 07:00, Europe/London"
assert len(preview["nextRuns"]) == 3
```

```ts tab="TypeScript"
// The preview writes nothing; it shows the words and the next three runs, so the rule is read before it is trusted.
const preview = await ops.workflows.schedules.preview(rule);
assert.equal(preview.words, 'Every 15 minutes from 07:00, Europe/London');
assert.equal(preview.nextRuns.length, 3);
```

```bash tab="CLI"
# The preview writes nothing; it shows the words and the next three runs, so the rule is read before it is trusted.
opsai workflows --json schedule preview "${RULE[@]}" \
  | jq -e '.words == "Every 15 minutes from 07:00, Europe/London" and (.nextRuns | length == 3)'
```

Expected: the rule in words and three next runs.

### 2. Save it on the trigger and read it back

```python tab="Python" tab-group="language"
# A saved schedule applies at once to the live version, and what is shown later is what was saved.
saved = ops.workflows.schedules.save("morning_report", "start", **RULE)
shown = ops.workflows.schedules.show("morning_report", "start")
assert saved["words"] == shown["words"] == preview["words"]
assert shown["rule"] == saved["rule"]
```

```ts tab="TypeScript"
// A saved schedule applies at once to the live version, and what is shown later is what was saved.
const saved = await ops.workflows.schedules.save('morning_report', 'start', rule);
const shown = await ops.workflows.schedules.show('morning_report', 'start');
assert.equal(saved.words, preview.words);
assert.equal(shown.words, preview.words);
assert.deepEqual(shown.rule, saved.rule);
```

```bash tab="CLI"
# A saved schedule applies at once to the live version, and what is shown later is what was saved.
opsai workflows --json schedule save morning_report --step start "${RULE[@]}" > /dev/null
opsai workflows --json schedule show morning_report --step start \
  | jq -e '.words == "Every 15 minutes from 07:00, Europe/London" and .rule.every == 15'
```

Expected: the same words and the same rule.

### 3. A rule that runs too often is refused by its field

```python tab="Python" tab-group="language"
# Two minutes is under the floor; the refusal names the field to change instead of saving a rule nobody meant.
with pytest.raises(BadRequest) as refused:
    ops.workflows.schedules.save("morning_report", "start", kind="every", every=2, unit="minutes")
assert refused.value.details["field"] == "every"
```

```ts tab="TypeScript"
// Two minutes is under the floor; the refusal names the field to change instead of saving a rule nobody meant.
await assert.rejects(
  ops.workflows.schedules.save('morning_report', 'start', { kind: 'every', every: 2, unit: 'minutes' }),
  { details: { field: 'every' } },
);
```

```bash tab="CLI"
# Two minutes is under the floor; the refusal names the field to change instead of saving a rule nobody meant.
if refused=$(opsai workflows schedule save morning_report --step start --kind every --set every=2 --set unit=minutes 2>&1); then exit 1; fi
grep -q 'At least 5 minutes' <<<"$refused"
```

Expected: refused with the field `every` and the words "At least 5 minutes on this install", and the saved rule is unchanged.

## In the api layer

Check 4 is the tick a scheduler sends: `POST /v1/runs` with a run key, the tick's values and, for a later one, how many
seconds to wait. A due tick starts one run that ends with the tick's day; the same key returns that run and starts no
second; another key starts another; a tick due in an hour stays queued; a tick without the day the trigger requires is
refused naming it. The command line has no run key yet, so this stays in `api.py`.

## In the console

The ui layer is `ui.mjs`, checks 20 to 34: a schedule saved through the api opens on the Schedule trigger's sheet with
its rule in words and three next runs in the chosen zone; a save applies at once and names the person who changed it; a
rule under the floor, with no weekday or with hours that end before they start is refused beside its field and what was
typed stays; a paused workflow says no scheduled runs and offers Resume; a member reads the rule and has no Save or
Clear; Clear asks what stops first; an agent is scheduled from its Channels tab. The command line has no run key yet,
so the tick stays in `api.py`.

## Gaps

This page does not pass while a row here is open. Each row is a product change with its card to file.

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Start a run with a run key and a delay from the command line (card: bugs-agents) | 4 | CLI | `opsai runs start` takes no run key or delay, so a scheduler's tick has no CLI tab | `sdk/python/src/ops_ai/_cli/runs.py:23` |

## What proves it

> [!IMPORTANT]
> Check 4 fails if the same key starts a second run: the returned run is not the first. Step 3 fails if the floor is
> lost: the save succeeds and nothing is refused. The worker's schedule clock (a run per slot, a catch-up after an
> outage, the days the clocks change) is `services/agents-service/tests/engine/test_schedule_clock.py` and
> `packages/ops_store/tests/test_schedule_kinds.py`, not this page.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no model is called |
| Replaces | `uc-workflows-1`'s four scripts and its page |
