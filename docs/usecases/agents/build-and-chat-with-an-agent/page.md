# Build an agent and chat with it

Status: current.

In this example we will draft a policy desk agent for a bank, give it a knowledge search tool, test it, publish it, and have a colleague chat with it. It assumes a signed-in builder and a colleague in the same team, and a model alias named `bank-standard`.

| Use case | |
|---|---|
| Id | `uc-018` |
| Area | Agents |
| Runs | api, Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-018` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder drafts an agent, edits it, publishes it, and a colleague chats with it; the agent runs on the model its publisher chose | api | 1-6 | 6 |
| S2 | A developer does the same with the Python and TypeScript SDKs | sdk | 1-6 | 6 |
| S3 | A developer does the same from a file with `opsai` | cli | 1-6 | 6 |
| S4 | A builder makes the agent in the console, grants the tool, requests publish, and the published agent answers in Chat | ui | 7 | 7 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the agent | Builder | the `builder` profile |
| Ravi Menon, who asks it about the policy | Viewer | the `viewer` profile |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import BadRequest, OpsError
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
cat > policy-desk.yaml <<'YAML'
name: Policy desk
role: Answers questions about the control policy
model: bank-standard
instructions: Search the knowledge base before you answer.
YAML
sed 's/Policy desk/Policy desk draft/; s/bank-standard/no-such-alias/' policy-desk.yaml > stray.yaml
```

## Steps

### 1. Draft the agent

```python tab="Python" tab-group="language"
# A draft is not live, so nobody can chat with it yet.
agent = builder.agents.apply({
    "name": "Policy desk",
    "role": "Answers questions about the control policy",
    "model": "bank-standard",
    "instructions": "Search the knowledge base before you answer.",
})
assert agent["availability"] == "not_published"
```

```ts tab="TypeScript"
// A draft is not live, so nobody can chat with it yet.
const agent = await builder.agents.apply({
  name: 'Policy desk',
  role: 'Answers questions about the control policy',
  model: 'bank-standard',
  instructions: 'Search the knowledge base before you answer.',
});
assert.equal(agent.availability, 'not_published');
```

```bash tab="CLI"
# A draft is not live, so nobody can chat with it yet.
AGENT=$(opsai agents apply policy-desk.yaml --json | jq -r .id)
opsai agents export "$AGENT" --json | jq -e '.availability == "not_published"'
```

Expected: a draft that nobody can chat with yet.

### 2. A colleague's chat with the draft is refused

```python tab="Python" tab-group="language"
# The same call is answered after the publish in step 6, so the publish is what changed it.
with pytest.raises(BadRequest) as refused:
    colleague.agents.chat(agent["id"], "What does the policy say about overdue control reviews?")
assert refused.value.code == "agent_not_published"
```

```ts tab="TypeScript"
// The same call is answered after the publish in step 6, so the publish is what changed it.
await assert.rejects(colleague.agents.chat(agent.id, 'What does the policy say about overdue control reviews?'), {
  code: 'agent_not_published',
});
```

```bash tab="CLI"
# The same call is answered after the publish in step 6, so the publish is what changed it.
if refused=$(opsai agents chat "$AGENT" --message "What does the policy say about overdue control reviews?" --profile viewer 2>&1); then exit 1; fi
grep -q 'agent_not_published' <<<"$refused"
```

Expected: refused, because a draft is not live.

### 3. Give it the search tool and test it

```python tab="Python" tab-group="language"
# The test turn runs the draft with its tool, on the model alias its publisher chose.
agent = builder.agents.grant_tools(agent["id"], ["search_knowledge"])
assert agent["toolIds"] == ["search_knowledge"] and agent["publishedVersion"] is None
turn = builder.agents.test(agent["id"], "What does the policy say about overdue control reviews?")
assert turn["model"] == "bank-standard"
```

```ts tab="TypeScript"
// The test turn runs the draft with its tool, on the model alias its publisher chose.
const granted = await builder.agents.grantTools(agent.id, ['search_knowledge']);
assert.deepEqual(granted.toolIds, ['search_knowledge']);
assert.equal(granted.publishedVersion, null);
const turn = await builder.agents.test(agent.id, 'What does the policy say about overdue control reviews?');
assert.equal(turn.model, 'bank-standard');
```

```bash tab="CLI"
# The test turn runs the draft with its tool, on the model alias its publisher chose.
opsai agents grant-tools "$AGENT" search_knowledge --json | jq -e '.toolIds == ["search_knowledge"] and .publishedVersion == null'
opsai agents test "$AGENT" --message "What does the policy say about overdue control reviews?" --json | jq -e '.model == "bank-standard"'
```

Expected: the draft holds the tool and is still unpublished; the test turn reports the model `bank-standard`.

### 4. A model nobody serves is refused at publish

```python tab="Python" tab-group="language"
# A typo in the alias is caught when the agent is published, not when a customer first asks.
stray = builder.agents.apply({"name": "Policy desk draft", "role": "Answers questions about the control policy", "model": "no-such-alias"})
with pytest.raises(OpsError) as unserved:
    builder.agents.publish(stray["id"], note="Try the alias")
assert unserved.value.code == "unknown_model_alias"
```

```ts tab="TypeScript"
// A typo in the alias is caught when the agent is published, not when a customer first asks.
const stray = await builder.agents.apply({ name: 'Policy desk draft', role: 'Answers questions about the control policy', model: 'no-such-alias' });
await assert.rejects(builder.agents.publish(stray.id, 'Try the alias'), { code: 'unknown_model_alias' });
```

```bash tab="CLI"
# A typo in the alias is caught when the agent is published, not when a customer first asks.
STRAY=$(opsai agents apply stray.yaml --json | jq -r .id)
if refused=$(opsai agents publish "$STRAY" --note "Try the alias" 2>&1); then exit 1; fi
grep -q 'unknown_model_alias' <<<"$refused"
```

Expected: refused with `unknown_model_alias`; the agent of step 1 is not touched.

### 5. Publish it

```python tab="Python" tab-group="language"
# The team's publish setting decides who approves; this team publishes at once (uc-114 sets it).
review = builder.agents.publish(agent["id"], note="Ready for the card team")
assert review["kind"] == "agent_publish" and review["status"] == "approved"
```

```ts tab="TypeScript"
// The team's publish setting decides who approves; this team publishes at once (uc-114 sets it).
const review = await builder.agents.publish(agent.id, 'Ready for the card team');
assert.equal(review.kind, 'agent_publish');
assert.equal(review.status, 'approved');
```

```bash tab="CLI"
# The team's publish setting decides who approves; this team publishes at once (uc-114 sets it).
opsai agents publish "$AGENT" --note "Ready for the card team" --json | jq -e '.kind == "agent_publish" and .status == "approved"'
```

Expected: an `agent_publish` review, approved at once under this team's publish setting; the agent is live. A team that asks for a second person sees the review wait (`get-a-publish-reviewed`).

### 6. A colleague's chat is answered after the publish

```python tab="Python" tab-group="language"
# The call is the one step 2 refused; it is answered now.
reply = colleague.agents.chat(agent["id"], "What does the policy say about overdue control reviews?")
assert reply["text"]
```

```ts tab="TypeScript"
// The call is the one step 2 refused; it is answered now.
const reply = await colleague.agents.chat(agent.id, 'What does the policy say about overdue control reviews?');
assert.ok(reply.text);
```

```bash tab="CLI"
# The call is the one step 2 refused; it is answered now.
opsai agents chat "$AGENT" --message "What does the policy say about overdue control reviews?" --profile viewer --json | jq -e '(.text | length) > 0'
```

Expected: the reply carries an answer.

## Gaps

This page does not pass while a row here is open.

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| A real answer from the staging agents (card: bugs-agents) | 6 | Python, TypeScript, CLI | On staging the agents run on the test model, which echoes the question back instead of answering it, so the api run there fails check 6 | `ALIAS` in `api.py` names the roles team's default chat alias |

## What proves it

> [!IMPORTANT]
> Steps 2 and 6 make the same chat call. It is refused before the publish and answered after it, so the answer is the
> publish's doing. Step 3 fails when the tool is not granted or the test turn runs on another model; step 4 fails when
> a publish names a model nobody serves. The api check 6 also fails when the reply names no search, so the tool ran.

## In the console

| # | Step | Expected |
|---|---|---|
| 1 | Agents, New agent, a name, a role and a model | The agent page opens; the Model list offers what publish accepts; the header says Not published |
| 2 | Add tools, search for a tool by name, pick it | The grant saves into the one draft, with no Save dialog |
| 3 | Request publish with a note | A review is opened; the header drops Request publish once it is decided |
| 4 | Chat with the agent | The reply shows the tool ran |

## Details

| | |
|---|---|
| Services the run starts | platform, agents and models services on the scripted model |
| Service tests that hold the inner checks | `services/agents-service/tests/api/test_agent_registry.py` (`test_an_agents_model_alias_is_checked_at_publish_and_used_by_its_turns`, `test_pause_stops_new_threads_and_resume_serves_again`); `services/agents-service/tests/api/test_turns_through_models_service.py` (`test_an_agents_turn_runs_on_its_alias_with_this_services_key`, `test_a_graph_runs_record_and_models_service_name_the_same_alias_and_request`, `test_a_refusal_answers_the_test_turn_with_its_status_and_code`, `test_a_refusal_ends_a_streamed_turn_with_its_code_and_a_reload_keeps_it`); `test_the_alias_picker_lists_exactly_what_publish_accepts`, `test_created_agent_serves_only_after_publish` and `test_restore_copies_into_a_new_draft_and_delete_waits_for_its_workflows` in `test_agent_registry.py` |
