# Chat with an agent

Status: current.

In this example we will draft an IT help desk agent, give it a laptop lookup tool, test it, publish it, and have a colleague chat with it. It assumes a signed-in builder and a signed-in viewer in the same team, and a model that calls the lookup when asked about a device.

| Use case | |
|---|---|
| Id | `uc-018` |
| Area | Agents |
| Runs | Python, TypeScript, CLI; console steps in their own script |
| Run it | `make usecase-test UC=uc-018` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The help desk lead who builds the agent | Builder | the `builder` profile |
| A colleague who asks it about a laptop | Viewer | the `viewer` profile |

The run starts the agents service on a scripted model: it calls `open_case` when asked about a device and answers
"I could not find that." when it has no tool to call. No model provider is called.

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import BadRequest
import pytest

builder = OpsAI(profile="builder")
colleague = OpsAI(profile="viewer")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const builder = new OpsAI({ profile: 'builder' });
const colleague = new OpsAI({ profile: 'viewer' });
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
cat > laptop-helper.yaml <<'YAML'
apiVersion: ops.ai/v2
name: Laptop helper
role: Answers questions about a person's laptop
model: bank-standard
instructions: Look up the device before you answer.
YAML
```

## Steps

### 1. Draft the agent

```python tab="Python" tab-group="language"
agent = builder.agents.apply_spec({
    "apiVersion": "ops.ai/v2",
    "name": "Laptop helper",
    "role": "Answers questions about a person's laptop",
    "model": "bank-standard",
    "instructions": "Look up the device before you answer.",
})
agent_id = agent["agentId"]
assert builder.agents.get(agent_id)["availability"] == "not_published"
```

```ts tab="TypeScript"
const agent = await builder.agents.applySpec({
  apiVersion: 'ops.ai/v2',
  name: 'Laptop helper',
  role: "Answers questions about a person's laptop",
  model: 'bank-standard',
  instructions: 'Look up the device before you answer.',
});
assert.equal((await builder.agents.get(agent.agentId)).availability, 'not_published');
```

```bash tab="CLI"
APPLIED=$(opsai agents --json apply laptop-helper.yaml)
jq -e '.action == "created"' <<<"$APPLIED"
AGENT=$(jq -r .agentId <<<"$APPLIED")
```

Expected: a draft at version 1 that nobody can chat with yet.

### 2. A chat with the draft is refused

```python tab="Python" tab-group="language"
with pytest.raises(BadRequest) as refused:
    colleague.agents.chat(agent_id, 'call open_case {"subject": "Is laptop LT-2291 under warranty?"}')
assert refused.value.code == "agent_not_published"
```

```ts tab="TypeScript"
await assert.rejects(colleague.agents.chat(agent.agentId, 'call open_case {"subject": "Is laptop LT-2291 under warranty?"}'), {
  code: 'agent_not_published',
});
```

```bash tab="CLI"
if refused=$(opsai agents --profile viewer chat "$AGENT" --message 'call open_case {"subject": "Is laptop LT-2291 under warranty?"}' 2>&1); then exit 1; fi
grep -q '^agent_not_published:' <<<"$refused"
```

Expected: refused, because a draft is not live.

### 3. Give it the case tool and test it

```python tab="Python" tab-group="language"
granted = builder.agents.update(agent_id, {"toolIds": ["open_case"]})
assert granted["spec"]["toolIds"] == ["open_case"] and builder.agents.get(agent_id)["publishedVersion"] is None

turn = builder.agents.test(agent_id, 'call open_case {"subject": "Is laptop LT-2291 under warranty?"}')
# A write is planned first, so the turn lists the plan beside the case it opens.
assert "open_case" in [call["name"] for call in turn["toolCalls"]]
assert turn["model"] == "bank-standard"
```

```ts tab="TypeScript"
const granted = await builder.agents.update(agent.agentId, { toolIds: ['open_case'] });
assert.deepEqual(granted.spec.toolIds, ['open_case']);
assert.equal((await builder.agents.get(agent.agentId)).publishedVersion, null);

const turn = await builder.agents.test(agent.agentId, 'call open_case {"subject": "Is laptop LT-2291 under warranty?"}');
// A write is planned first, so the turn lists the plan beside the case it opens.
assert.ok(turn.toolCalls.some((call: { name: string }) => call.name === 'open_case'));
assert.equal(turn.model, 'bank-standard');
```

```bash tab="CLI"
echo "toolIds: [open_case]" >> laptop-helper.yaml
opsai agents --json apply laptop-helper.yaml | jq -e '.action == "saved"'
opsai agents --json test "$AGENT" --message 'call open_case {"subject": "Is laptop LT-2291 under warranty?"}' \
  | jq -e '(any(.toolCalls[]; .name == "open_case")) and .model == "bank-standard"'
```

Expected: the draft holds the tool and is still unpublished; the test turn calls `open_case` on the agent's model.

### 4. Publish it

```python tab="Python" tab-group="language"
review = builder.agents.publish(agent_id, note="Ready for the help desk")
assert review["kind"] == "agent_publish" and review["status"] == "approved"
```

```ts tab="TypeScript"
const review = await builder.agents.publish(agent.agentId, 'Ready for the help desk');
assert.equal(review.kind, 'agent_publish');
assert.equal(review.status, 'approved');
```

```bash tab="CLI"
opsai agents --json publish "$AGENT" --note "Ready for the help desk" \
  | jq -e '.kind == "agent_publish" and .status == "approved"'
```

Expected: a publish review, approved at once because the run's team approves its own publishes.

### 5. A colleague's chat is answered after the lookup

```python tab="Python" tab-group="language"
reply = colleague.agents.chat(agent_id, 'call open_case {"subject": "Is laptop LT-2291 under warranty?"}')
assert "open_case" in [call["name"] for call in reply["toolCalls"]]
assert reply["text"] == "Here is what I found."
```

```ts tab="TypeScript"
const reply = await colleague.agents.chat(agent.agentId, 'call open_case {"subject": "Is laptop LT-2291 under warranty?"}');
assert.ok(reply.toolCalls.some((call: { name: string }) => call.name === 'open_case'));
assert.equal(reply.text, 'Here is what I found.');
```

```bash tab="CLI"
opsai agents --profile viewer --json chat "$AGENT" --message 'call open_case {"subject": "Is laptop LT-2291 under warranty?"}' \
  | jq -e 'any(.toolCalls[]; .name == "open_case") and .text == "Here is what I found."'
```

Expected: the reply comes after `open_case` returns.

## Gaps

This page does not pass while a row here is open. Each open gap is a product change tracked on its own; no test helper stands in for it.

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|

## What proves it

> [!IMPORTANT]
> Steps 2 and 5 make the same chat call. It is refused before the publish and answered after it, so the answer is the
> publish's doing. Without the tool granted in step 3 the scripted model answers "I could not find that." and step 5
> fails.

## In the console

| # | Step | Expected |
|---|---|---|
| 1 | Agents, New agent, Start blank or Upload spec with a `.yaml` file | The agent page opens on Instructions; the header says Not published |
| 2 | Edit the brief; the page saves it by itself | The draft is saved with no dialog |
| 3 | Tools, Add tools, pick `open_case` | The grant saves into the same draft |
| 4 | Ask in the test panel beside the brief | The reply shows the tool ran |
| 5 | Request publish with a note | A publish review opens; the header drops Request publish when it is approved |
| 6 | Chat with the published agent | The reply shows the tool ran |

## Details

| | |
|---|---|
| Services the run starts | platform, agents and models services on the scripted model |
| Console script | `docs/usecases/agents-service/scripts/test-uc-018-ui.mjs` |
| Also | `docs/usecases/agents-service/scripts/test-uc-018-api.py` checks the raw routes |
