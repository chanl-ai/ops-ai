# An agent finds a workflow and runs it

Status: draft. In this example, a builder gives an agent the search_tools tool; the agent finds a workflow by search, runs it, and its own agent step answers by the schema the workflow asked for. It assumes a builder, an agent with search_tools and a published workflow, on the scripted model.

| Use case | |
|---|---|
| Id | `uc-084` |
| Area | Workflows |
| Runs | Python, TypeScript, CLI; console steps in `ui.mjs`; the api script is still in agents-service/scripts |
| Run it | `make usecase-test UC=uc-084` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A published workflow is offered to agents as a tool with its input schema, and an agent's grant of it takes effect once the agent is published | sdk, cli | 1-2 | 1, 2 |
| S2 | The agent searches its tools, starts the workflow and its agent step answers by schema | ui, api | ui.mjs, api script | see the scripts |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds and starts the workflows | Builder | the `builder` profile |

## Before you start

The Python, TypeScript and CLI steps sign in as the builder profile on the stack `make up` started. They stop at the grant: an agent's chat turn needs the scripted model's demo rules, which the console and api scripts start. The ui layer starts its own stack on the scripted model. No real model is called.

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

builder = OpsAI(profile="builder")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const builder = new OpsAI({ profile: 'builder' });
const node = (id: string, type: string, name: string, parameters: object = {}) => ({ id, type, typeVersion: 1, name, parameters });
const link = (from: string, to: string) => ({ from: { node: from, port: 'payload' }, to: { node: to, port: 'in' } });
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
```

## Steps

### 1. A published workflow is offered to agents as a tool

```python tab="Python" tab-group="language"
# An agent can only use what the tool list offers, so the workflow must appear there under its name.
builder.workflows.apply("""
schemaVersion: 2
id: loan_summary_desk
name: Loan summary
nodes:
- id: start
  type: ops.trigger.request
  typeVersion: 1
  name: Summary requested
  parameters:
    inputSchema: {type: object, required: [customer], properties: {customer: {type: string, title: Customer}}}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Summarised, parameters: {outcome: summarised}}
connections:
- {from: {node: start, port: payload}, to: {node: done, port: in}}
""")
builder.workflows.publish("loan_summary_desk")
offered = [t for t in builder.agents.tool_options("loan summary") if t["id"] == "workflow:loan_summary_desk"]
assert len(offered) == 1 and (offered[0]["label"], offered[0]["hint"]) == ("Loan summary", "Workflows")
```

```ts tab="TypeScript"
// An agent can only use what the tool list offers, so the workflow must appear there under its name.
await builder.workflows.apply({
  schemaVersion: 2,
  id: 'loan_summary_desk',
  name: 'Loan summary',
  nodes: [
    node('start', 'ops.trigger.request', 'Summary requested', {
      inputSchema: { type: 'object', required: ['customer'], properties: { customer: { type: 'string', title: 'Customer' } } },
    }),
    node('done', 'ops.flow.end', 'Summarised', { outcome: 'summarised' }),
  ],
  connections: [link('start', 'done')],
});
await builder.workflows.publish('loan_summary_desk');
const offered = (await builder.agents.toolOptions('loan summary')).filter((t: any) => t.id === 'workflow:loan_summary_desk');
assert.equal(offered.length, 1);
assert.deepEqual([offered[0].label, offered[0].hint], ['Loan summary', 'Workflows']);
```

```bash tab="CLI"
# An agent can only use what the tool list offers, so the workflow must appear there under its name.
cat > loan-summary.yaml <<'YAML'
schemaVersion: 2
id: loan_summary_desk
name: Loan summary
nodes:
- id: start
  type: ops.trigger.request
  typeVersion: 1
  name: Summary requested
  parameters:
    inputSchema: {type: object, required: [customer], properties: {customer: {type: string, title: Customer}}}
- {id: done, type: ops.flow.end, typeVersion: 1, name: Summarised, parameters: {outcome: summarised}}
connections:
- {from: {node: start, port: payload}, to: {node: done, port: in}}
YAML
opsai workflows --json apply loan-summary.yaml > /dev/null
opsai workflows --json publish loan_summary_desk > /dev/null
opsai agents tool-options --search "loan summary" --json | jq -e '[.[] | select(.id == "workflow:loan_summary_desk" and .label == "Loan summary" and .hint == "Workflows")] | length == 1'
```

Expected: one tool, `workflow:loan_summary_desk`, listed under Workflows as Loan summary.

### 2. Grant it to an agent

```python tab="Python" tab-group="language"
# A grant is on the draft until the agent is published, so the live agent keeps its old tools until then.
agent = builder.agents.apply({"name": "Loan desk", "role": "Summarises a customer's loans"})
builder.agents.grant_tools(agent["id"], ["workflow:loan_summary_desk"])
assert builder.agents.get(agent["id"])["toolIds"] == ["workflow:loan_summary_desk"]
```

```ts tab="TypeScript"
// A grant is on the draft until the agent is published, so the live agent keeps its old tools until then.
const agent = await builder.agents.apply({ name: 'Loan desk', role: "Summarises a customer's loans" });
await builder.agents.grantTools(agent.id, ['workflow:loan_summary_desk']);
assert.deepEqual((await builder.agents.get(agent.id)).toolIds, ['workflow:loan_summary_desk']);
```

```bash tab="CLI"
# A grant is on the draft until the agent is published, so the live agent keeps its old tools until then.
echo '{"name": "Loan desk", "role": "Summarises a customer'"'"'s loans"}' > loan-desk.json
AGENT=$(opsai agents apply loan-desk.json --json | jq -r .id)
opsai agents grant-tools "$AGENT" workflow:loan_summary_desk --json | jq -e '.toolIds == ["workflow:loan_summary_desk"]'
```

Expected: the agent's draft holds the workflow as a tool. The chat turns that search for it and start it are in `ui.mjs` and the api script.

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Search finds the granted workflow for a signed-in builder (card: bugs-workflows) | not a step here | ui | `search_tools` answers with no tools in James's chat although the agent holds `workflow:customer_summary` and the directory lists it | `docs/usecases/workflows/an-agent-finds-and-runs-a-workflow/ui.mjs` |

## What proves it

> [!IMPORTANT]
> Step 1 fails when a published workflow is not offered to agents under its name. Step 2 fails when the grant is not held on the agent's draft. The numbered checks in ui.mjs and in the api script in agents-service/scripts hold the search, the run and the agent step's answer.

## Details

| | |
|---|---|
| Services the run starts | platform and agents services and the workflow worker; no real model is called |
| Replaces | the old uc-084 scripts (moved as they were). uc-124, uc-568 and uc-620 are other document-step scripts still in their service folders. |
