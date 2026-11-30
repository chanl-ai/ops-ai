# Edit an agent's brief and skills

Status: draft for review. Layers: sdk, cli and ui.

In this example we will change the brief of an IT help desk agent that already has a skill and a tool, then read it
back and check that the edit kept the skill, the tool and the model. It assumes a signed-in builder and a published
skill the agent can load.

| Use case | |
|---|---|
| Id | `uc-965` |
| Area | Agents |
| Runs | Python, TypeScript, CLI; console steps in their own script |
| Run it | `make usecase-test UC=uc-965` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder rewrites an agent's brief and the saved agent keeps its skill, tool and model | sdk | 1-4 | 4 |
| S2 | The same edit from a spec file on the command line keeps them too | cli | 1-4 | 4 |
| S3 | The builder edits the brief and attaches a skill on the agent page, reloads and finds both saved | ui | 1-4 | 4 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The help desk lead who owns the agent | Builder | the `builder` profile |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

builder = OpsAI(profile="builder")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const builder = new OpsAI({ profile: 'builder' });
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
```

```yaml title="replace-a-laptop.yaml"
name: Replace a damaged laptop
useWhen: A person reports a laptop that is cracked, wet or will not start.
loading: on_match
instructions: Ask for the asset tag, check the warranty, then book a swap at the service desk.
```

```yaml title="laptop-helper.yaml"
apiVersion: ops.ai/v2
name: Laptop helper
role: Answers questions about a person's laptop
model: bank-standard
instructions: Look up the device before you answer.
toolIds: [open_case]
```

## Steps

### 1. Start the agent with a tool and a first brief

```python tab="Python" tab-group="language"
# A spec file is the whole agent, so the later edit has a tool, a model and a brief to keep.
agent = builder.agents.apply_spec({
    "apiVersion": "ops.ai/v2",
    "name": "Laptop helper",
    "role": "Answers questions about a person's laptop",
    "model": "bank-standard",
    "instructions": "Look up the device before you answer.",
    "toolIds": ["open_case"],
})
assert agent["action"] == "created"
```

```ts tab="TypeScript"
// A spec file is the whole agent, so the later edit has a tool, a model and a brief to keep.
const agent = await builder.agents.applySpec({
  apiVersion: 'ops.ai/v2',
  name: 'Laptop helper',
  role: "Answers questions about a person's laptop",
  model: 'bank-standard',
  instructions: 'Look up the device before you answer.',
  toolIds: ['open_case'],
});
assert.equal(agent.action, 'created');
```

```bash tab="CLI"
# A spec file is the whole agent, so the later edit has a tool, a model and a brief to keep.
AGENT=$(opsai agents --json apply laptop-helper.yaml | jq -r .agentId)
```

Expected: a draft with the tool and the first brief.

### 2. Publish a skill and attach it

```python tab="Python" tab-group="language"
# A skill is pinned at its published version, so it is published before the agent holds it.
skill = builder.skills.create({
    "name": "Replace a damaged laptop",
    "useWhen": "A person reports a laptop that is cracked, wet or will not start.",
    "instructions": "Ask for the asset tag, check the warranty, then book a swap at the service desk.",
})
builder.skills.publish(skill["id"], note="Ready for the help desk")
added = builder.agents.add_reference(agent["agentId"], "skill", skill["id"])
assert added["added"]
```

```ts tab="TypeScript"
// A skill is pinned at its published version, so it is published before the agent holds it.
const skill = await builder.skills.create({
  name: 'Replace a damaged laptop',
  useWhen: 'A person reports a laptop that is cracked, wet or will not start.',
  instructions: 'Ask for the asset tag, check the warranty, then book a swap at the service desk.',
});
await builder.skills.publish(skill.id, 'Ready for the help desk');
const added = await builder.agents.addReference(agent.agentId, 'skill', skill.id);
assert.ok(added.added.length > 0);
```

```bash tab="CLI"
# A skill is pinned at its published version, so it is published before the agent holds it.
SKILL=$(opsai skills --json apply replace-a-laptop.yaml | jq -r .id)
opsai skills publish "$SKILL" --note "Ready for the help desk"
opsai agents --json add-reference "$AGENT" skill "$SKILL" | jq -e '.added | length > 0'
```

Expected: the skill is live and the agent holds it as a new draft.

### 3. Rewrite the brief and save

```python tab="Python" tab-group="language"
brief = "Look up the device, then check the warranty before you answer. Offer a swap when it is damaged."
saved = builder.agents.update(agent["agentId"], {"instructions": brief})
assert saved["spec"]["instructions"] == brief
```

```ts tab="TypeScript"
const brief = 'Look up the device, then check the warranty before you answer. Offer a swap when it is damaged.';
const saved = await builder.agents.update(agent.agentId, { instructions: brief });
assert.equal(saved.spec.instructions, brief);
```

```bash tab="CLI"
# Edit the exported file, not the first one: the export holds everything the agent has now.
opsai agents export "$AGENT" --format yaml > laptop-helper.yaml
sed -i.bak 's/^instructions: .*/instructions: Look up the device, then check the warranty before you answer. Offer a swap when it is damaged./' laptop-helper.yaml
opsai agents --json apply laptop-helper.yaml | jq -e '.action == "saved"'
```

Expected: a new draft version that holds the new brief.

### 4. Read it back and check nothing was dropped

```python tab="Python" tab-group="language"
# A fresh read, as after a reload: only what the server stored counts.
reloaded = builder.agents.spec(agent["agentId"])["spec"]
assert reloaded["instructions"].startswith("Look up the device, then check the warranty")
assert reloaded["toolIds"] == ["open_case"] and reloaded["model"] == "bank-standard"
assert [s["id"] if isinstance(s, dict) else s for s in reloaded["skills"]] == [skill["id"]]
```

```ts tab="TypeScript"
// A fresh read, as after a reload: only what the server stored counts.
const reloaded = (await builder.agents.spec(agent.agentId)).spec;
assert.match(reloaded.instructions, /^Look up the device, then check the warranty/);
assert.deepEqual(reloaded.toolIds, ['open_case']);
assert.equal(reloaded.model, 'bank-standard');
assert.deepEqual(reloaded.skills.map((s: string | { id: string }) => (typeof s === 'string' ? s : s.id)), [skill.id]);
```

```bash tab="CLI"
# A fresh read, as after a reload: only what the server stored counts.
opsai agents --json export "$AGENT" --format json | jq -e --arg skill "$SKILL" '
  (.instructions | startswith("Look up the device, then check the warranty"))
  and .toolIds == ["open_case"] and .model == "bank-standard"
  and ([.skills[] | if type == "object" then .id else . end] == [$skill])'
```

Expected: the new brief, and the same tool, model and skill as before the edit.

## Gaps

This page does not pass while a row here is open. Each open gap is a product change tracked on its own; no test helper stands in for it.

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|

## What proves it

> [!IMPORTANT]
> Step 4 reads the saved agent again, as a person does after a reload. A save that wrote the brief and left out the
> skill pin, the tool or the model fails there. Without step 3 the brief is still the first one and step 4 fails.

## In the console

| # | Step | Expected |
|---|---|---|
| 1 | Agents, open Laptop helper, Instructions | The brief shows as saved |
| 2 | Change the brief; the page saves it by itself | The save state reads Saved and the version is the draft's |
| 3 | Skills section, Attach skill, pick Replace a damaged laptop | The skill shows pinned under Skills |
| 4 | Reload the page | The new brief and the pinned skill are both there, and Tools still lists open_case |

## Details

| | |
|---|---|
| Services the run starts | platform, agents and models services on the scripted model |
| Console script | `docs/usecases/agents-service/scripts/test-uc-965-ui.mjs` |
