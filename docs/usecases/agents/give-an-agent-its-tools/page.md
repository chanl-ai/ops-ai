# Give an agent its tools

Status: current. The Python, TypeScript and CLI steps stop at step 3 until the gap below is fixed.

In this example we will take a bank's API to an agent: store its keys as secrets, import its OpenAPI document, have Security publish it, grant three of its operations to Branch Concierge, ask for an account, and have a second person approve a hold. It assumes a Security admin, a builder and an approver on the sample team, and the bank's API on a test address.

| Use case | |
|---|---|
| Id | `uc-086` |
| Area | Agents |
| Runs | api, Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-086` |

The design is [tool lifecycle](../../../architecture/tool-lifecycle.md). A builder also chooses an agent's tools by
app: searches for a tool, opens its app, adds all of the app's tools in one save, and reads the agent's tools grouped
by app with how many of the app's tools it holds. The search, the grouping and the counts come from the server.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder takes a bank API from import to an agent that reads at once, in the console | ui | 1-8 | 6 |
| S2 | A write is held until a person approves it, then runs once | ui | 9-10 | 10 |
| S3 | The call log names the agent, the approver and the outcome | ui | 11-12 | 11 |
| S4 | The same path through the Python and TypeScript SDKs | sdk | 1-12 | 10 |
| S5 | The same path from the command line | cli | 1-12 | 10 |
| S6 | A builder finds an app by one of its tools, adds all of its tools in one save and reads them back counted by app | api | 13-15 | 14 |
| S7 | The agent page lists its tools under their app and Add tools finds a tool through its app | ui | 13 | 13 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who builds the agent | Builder | the `builder` profile |
| Maya Okafor, who approves the write | Approver | the `approver` profile |
| Sam Adeyemi, Security admin | Security admin | the `security` profile |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

security = OpsAI(profile="security")
builder = OpsAI(profile="builder")
approver = OpsAI(profile="approver")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';

import { OpsAI } from '@chanl-ai/ops-ai';

const security = new OpsAI({ profile: 'security' });
const builder = new OpsAI({ profile: 'builder' });
const approver = new OpsAI({ profile: 'approver' });
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
```

## Steps

### 1. Allow the bank's host and range

```python tab="Python" tab-group="language"
# The gateway reaches only hosts Security has allowed, so the bank is listed first.
import json
import os

bank_range = json.load(open(os.environ["OPS_CONFIG"]))["profiles"]["security"]["bankRange"]
security.egress.allow_host("api.bank.test", "core banking")
security.egress.allow_range(bank_range, "core banking")
```

```ts tab="TypeScript"
// The gateway reaches only hosts Security has allowed, so the bank is listed first.
import { readFileSync } from 'node:fs';

const bankRange = JSON.parse(readFileSync(process.env.OPS_CONFIG!, 'utf8')).profiles.security.bankRange;
await security.egress.allowHost('api.bank.test', 'core banking');
await security.egress.allowRange(bankRange, 'core banking');
```

```bash tab="CLI"
# The gateway reaches only hosts Security has allowed, so the bank is listed first.
opsai egress --profile security allow-host api.bank.test --note 'core banking'
opsai egress --profile security allow-range "$(jq -r .profiles.security.bankRange "$OPS_CONFIG")" --note 'core banking'
```

Expected: both accepted. The saved sign-in names the private range the bank serves on.

### 2. Store the bank's two keys as secrets

```python tab="Python" tab-group="language"
# Keys live in secrets, stored by a Security admin in the team that uses them, so no page or log shows a value.
operations = security.with_team("team_ops")
operations.secrets.create("BANK_API_KEY", "dev-bank-key")
operations.secrets.create("STATEMENTS_API_KEY", "dev-bank-key")
```

```ts tab="TypeScript"
// Keys live in secrets, stored by a Security admin in the team that uses them, so no page or log shows a value.
const operations = security.withTeam('team_ops');
await operations.secrets.create('BANK_API_KEY', 'dev-bank-key');
await operations.secrets.create('STATEMENTS_API_KEY', 'dev-bank-key');
```

```bash tab="CLI"
# Keys live in secrets, stored by a Security admin in the team that uses them, so no page or log shows a value.
printf %s dev-bank-key | opsai secrets create BANK_API_KEY --profile security --team team_ops
printf %s dev-bank-key | opsai secrets create STATEMENTS_API_KEY --profile security --team team_ops
```

Expected: 201 each; no response shows the value.

### 3. Import the OpenAPI document, tick place_hold, untick get_statement, save the draft

```python tab="Python" tab-group="language"
# Reads come in ready to use; the write is chosen on purpose.
module = builder.tools.create_module("core_banking", "Core banking")
builder.tools.import_openapi(module["id"], "https://api.bank.test/openapi.json", ["get_account", "place_hold"])
```

```ts tab="TypeScript"
// Reads come in ready to use; the write is chosen on purpose.
const module = await builder.tools.createModule('core_banking', 'Core banking');
await builder.tools.importOpenapi(module.id, 'https://api.bank.test/openapi.json', ['get_account', 'place_hold']);
```

```bash tab="CLI"
# Reads come in ready to use; the write is chosen on purpose.
MODULE=$(opsai tools --json create core_banking --display-name "Core banking" | jq -r .id)
opsai tools import "$MODULE" https://api.bank.test/openapi.json --operation get_account --operation place_hold
```

Expected: reads are Read, `place_hold` is Write.

### 4. Request a security review; the Security approver publishes the module

```python tab="Python" tab-group="language"
# A module reaches agents only after Security publishes it.
asked = builder.tools.request_review(module["id"], "bank reads and one hold")
security.tools.decide_review(builder.tools.review_of(asked), "approved")
```

```ts tab="TypeScript"
// A module reaches agents only after Security publishes it.
const asked = await builder.tools.requestReview(module.id, 'bank reads and one hold');
await security.tools.decideReview(builder.tools.reviewOf(asked), 'approved');
```

```bash tab="CLI"
# A module reaches agents only after Security publishes it.
REVIEW=$(opsai tools --json request-review "$MODULE" --note "bank reads and one hold" | jq -r '.versions[] | select(.status == "in_review") | .reviewId')
opsai tools --profile security decide-review "$REVIEW" --decision approved
```

Expected: the module is published.

### 5. Import get_statement and publish a second version

```python tab="Python" tab-group="language"
# A new operation is a new version, reviewed like the first.
builder.tools.import_openapi(module["id"], "https://api.bank.test/openapi.json", ["get_statement"])
made = builder.tools.publish_version(module["id"], "statements")
security.tools.decide_review(builder.tools.review_of(made), "approved")
```

```ts tab="TypeScript"
// A new operation is a new version, reviewed like the first.
await builder.tools.importOpenapi(module.id, 'https://api.bank.test/openapi.json', ['get_statement']);
const made = await builder.tools.publishVersion(module.id, 'statements');
await security.tools.decideReview(builder.tools.reviewOf(made), 'approved');
```

```bash tab="CLI"
# A new operation is a new version, reviewed like the first.
opsai tools import "$MODULE" https://api.bank.test/openapi.json --operation get_statement
REVIEW=$(opsai tools --json publish "$MODULE" --note statements | jq -r '.versions[] | select(.status == "in_review") | .reviewId')
opsai tools --profile security decide-review "$REVIEW" --decision approved
```

Expected: the version is listed; `get_statement` has no `api_key` input.

### 6. Run get_account and get_statement from the test panel

```python tab="Python" tab-group="language"
# Both bank keys must resolve at call time, or the bank answers 401.
for tool, args in (("get_account", {"account_id": "CHQ-2219"}), ("get_statement", {"account_id": "CHQ-2219"})):
    builder.tools.run_module(module["id"], tool, args, real=True)
```

```ts tab="TypeScript"
// Both bank keys must resolve at call time, or the bank answers 401.
for (const [tool, args] of [['get_account', { account_id: 'CHQ-2219' }], ['get_statement', { account_id: 'CHQ-2219' }]] as const) {
  await builder.tools.runModule(module.id, tool, args, { real: true });
}
```

```bash tab="CLI"
# Both bank keys must resolve at call time, or the bank answers 401.
opsai tools run --module --real "$MODULE" get_account --input account_id=CHQ-2219
opsai tools run --module --real "$MODULE" get_statement --input account_id=CHQ-2219
```

Expected: both reach the bank.

### 7. Grant the three tools to Branch Concierge and publish it

```python tab="Python" tab-group="language"
# A write waits for a person only while the team asks before an agent changes anything.
security.with_team("team_ops").policies.set("toolWritesNeedApproval", True)
agent = next(a for a in builder.agents.list() if a["name"] == "Branch Concierge")
wanted = ["get_account", "get_statement", "place_hold"]
offered = {o["id"] for o in builder.agents.tool_options("Core banking")}
assert offered >= set(wanted), offered
builder.agents.grant_tools(agent["id"], wanted)
assert builder.agents.publish(agent["id"])["status"] == "approved"
```

```ts tab="TypeScript"
// A write waits for a person only while the team asks before an agent changes anything.
await security.withTeam('team_ops').policies.set('toolWritesNeedApproval', true);
const found = await Array.fromAsync(builder.agents.list());
const agent = found.find((a: { name: string }) => a.name === 'Branch Concierge');
const wanted = ['get_account', 'get_statement', 'place_hold'];
const offered = new Set((await builder.agents.toolOptions('Core banking')).map((o: { id: string }) => o.id));
assert.ok(wanted.every((id) => offered.has(id)));
await builder.agents.grantTools(agent.id, wanted);
assert.equal((await builder.agents.publish(agent.id)).status, 'approved');
```

```bash tab="CLI"
opsai policies set toolWritesNeedApproval true --profile security --team team_ops
AGENT=$(opsai agents --json list | jq -r '.[] | select(.name == "Branch Concierge") | .id')
opsai agents grant-tools "$AGENT" get_account get_statement place_hold
opsai agents --json publish "$AGENT" | jq -e '.status == "approved"'
```

Expected: the agent holds all three.

### 8. Ask the agent for an account

```python tab="Python" tab-group="language"
# A read runs at once on the agent's grant.
chat = builder.chat.start(agent["id"])["id"]
list(builder.chat.say(chat, 'call get_account {"account_id": "CHQ-2219"}'))
reply = [m for m in builder.chat.get(chat)["messages"] if m["role"] == "assistant"][-1]
assert reply["content"], reply
assert [call["name"] for call in reply["toolCalls"]] == ["get_account"], reply
```

```ts tab="TypeScript"
// A read runs at once on the agent's grant.
const chat = (await builder.chat.start(agent.id)).id;
await builder.chat.say(chat, 'call get_account {"account_id": "CHQ-2219"}');
const answered = (await builder.chat.get(chat)).messages.filter((m: { role: string }) => m.role === 'assistant').at(-1);
assert.ok(answered.content);
assert.deepEqual(answered.toolCalls.map((call: { name: string }) => call.name), ['get_account']);
```

```bash tab="CLI"
# A read runs at once on the agent's grant.
opsai chat say --agent "$AGENT" -m 'call get_account {"account_id": "CHQ-2219"}'
CHAT=$(opsai chat --json threads | jq -r '.[0].id')
opsai chat --json show "$CHAT" | jq -e '[.messages[] | select(.role == "assistant")] | last | (.content | length) > 0 and ([.toolCalls[].name] == ["get_account"])'
```

Expected: an answer; one call by the agent in the log.

### 9. Ask for a write: it is held

```python tab="Python" tab-group="language"
# A write waits for an approver before it reaches the bank.
list(builder.chat.say(chat, 'call place_hold {"account_id": "CHQ-2219", "amount": 25, "reason": "suspected fraud"}'))
held = [m for m in builder.chat.get(chat)["messages"] if m["role"] == "assistant"][-1]
assert any(w["state"] == "pending" for w in held["widgets"]), held
```

```ts tab="TypeScript"
// A write waits for an approver before it reaches the bank.
await builder.chat.say(chat, 'call place_hold {"account_id": "CHQ-2219", "amount": 25, "reason": "suspected fraud"}');
const held = (await builder.chat.get(chat)).messages.filter((m: { role: string }) => m.role === 'assistant').at(-1);
assert.ok(held.widgets.some((w: { state: string }) => w.state === 'pending'));
```

```bash tab="CLI"
# A write waits for an approver before it reaches the bank.
opsai chat say --thread "$CHAT" -m 'call place_hold {"account_id": "CHQ-2219", "amount": 25, "reason": "suspected fraud"}'
opsai chat --json show "$CHAT" | jq -e '[.messages[] | select(.role == "assistant")] | last | .widgets | any(.state == "pending")'
```

Expected: an approval card; no call logged and no new hold at the bank.

### 10. The approver approves it

```python tab="Python" tab-group="language"
# The approver decides the held write, and only then does the bank see it.
approver.tasks.approve(chat, password="northfield-demo")
```

```ts tab="TypeScript"
// The approver decides the held write, and only then does the bank see it.
await approver.tasks.approve(chat, { password: 'northfield-demo' });
```

```bash tab="CLI"
# The approver decides the held write, and only then does the bank see it.
echo northfield-demo | opsai tasks --profile approver approve "$CHAT" --password-stdin
```

Expected: one call runs and the bank holds exactly one new hold of 25.

### 11. The call log names the write

```python tab="Python" tab-group="language"
# The log is the record of who asked, who approved and how the call ended.
calls = approver.usage.list(tool="place_hold")
assert len(calls) == 1 and calls[0]["outcome"] == "ok", calls
```

```ts tab="TypeScript"
// The log is the record of who asked, who approved and how the call ended.
const calls = await approver.usage.list({ tool: 'place_hold' });
assert.equal(calls.length, 1);
assert.equal(calls[0].outcome, 'ok', JSON.stringify(calls));
```

```bash tab="CLI"
# The log is the record of who asked, who approved and how the call ended.
opsai tools --profile approver --json calls --tool place_hold | jq -e 'length == 1 and .[0].outcome == "ok"'
```

Expected: one row naming the agent, the approver and the outcome.

### 12. No key on any page

```python tab="Python" tab-group="language"
# A stored secret is never read back.
assert "dev-bank-key" not in json.dumps(builder.secrets.list())
```

```ts tab="TypeScript"
// A stored secret is never read back.
assert.ok(!JSON.stringify(await builder.secrets.list()).includes('dev-bank-key'));
```

```bash tab="CLI"
# A stored secret is never read back.
opsai secrets --json list | jq -e 'tostring | contains("dev-bank-key") | not'
```

Expected: no secret's listing carries its value. The console script checks the pages.

## Gaps

This page does not pass while a row here is open.

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Import from a discovery | 3, 5 | Python, TypeScript, CLI | `import_openapi` reads the operations from the discover answer, which now carries only `operationTotal` and the id of a stored discovery; the operations are a paged read of that discovery. The SDK and CLI cannot name `get_account` and `place_hold` to import (card: to file) | `sdk/python/src/ops_ai/_words.py:439-442`, `sdk/typescript/src/words.ts` |

The command line lists what an agent may be granted in one flat list (`opsai agents tool-options`); it cannot list an agent's tools by app as the console and the SDK can, so checks 13 to 15 have no CLI step (card: to file).

## What proves it

> [!IMPORTANT]
> Step 6's statement call answers 401 from the bank unless `{{STATEMENTS_API_KEY}}` in the query is resolved, and its
> `requestedUrl` carries the key unless the gateway scrubs it. Step 10 counts holds at the bank itself, so a write that
> ran twice or not at all fails it.

## In the console


`OPS_USECASE_MEDIA=1 make usecase-test UC=uc-086 LAYER=ui` writes the pictures and the clip beside this page (`media/`); the
script checks that the clip is under 15 s and 2 MB.

![The agents list, 1440 wide](https://opsai.chanl.ai/docs/usecases/agents/give-an-agent-its-tools/media/uc-086-agents-1440.png)
![The agents list, 390 wide](https://opsai.chanl.ai/docs/usecases/agents/give-an-agent-its-tools/media/uc-086-agents-390.png)
![The agent list, the agent holding its three tools and the module's call log](https://opsai.chanl.ai/docs/usecases/agents/give-an-agent-its-tools/media/uc-086-agent-with-three-tools.gif)


### Steps and results in the console

| # | Step | Expected |
|---|---|---|
| 1 | Sam (Security admin) allows the bank's host and range | 201 |
| 2 | A secret belongs to the team that uses it: Operations' two bank keys are added in Settings > Secrets | 201 each; no response or page shows the value |
| 3 | James imports `https://api.bank.test/openapi.json`, ticks `place_hold`, unticks `get_statement`, saves the draft | 201; reads are Read, `place_hold` is Write |
| 4 | James requests a security review; Nadia approves it on the module's Approval tab | the module is published |
| 5 | James imports `get_statement` into the module and publishes a version | the version is listed on the Versions tab; `get_statement` has no `api_key` input |
| 6 | James runs `get_account` and `get_statement` from the test panel against the test environment | both reach the bank (a missing or wrong key answers 401); the URL the statement route repeats shows `api_key=[secret]` |
| 7 | James grants `get_account`, `get_statement` and `place_hold` to Branch Concierge and publishes it | the agent holds the three |
| 8 | James asks `call get_account {"account_id": "CHQ-2219"}` | an answer; one call by the agent in the log |
| 9 | James asks `call place_hold {...25...}` | an approval card; no call logged and no new hold at the bank |
| 10 | Maya approves it in Reviews | one call runs and the bank holds exactly one new hold of 25 |
| 11 | James opens the module's Activity tab | the write's row names the agent that made it, Maya (by her sign-in email) as approver and the outcome, and links to the chat thread. The person who asked is not shown yet: the caller is the agents service until the runner signs a run context naming the user (planned, data-and-ai-gateways 4.3) |
| 12 | Every page | no page error, and the key never appears |
| 13 | James opens Branch Concierge's page, presses Add tools and types `place_hold` | the Tools section reads "3 of N tools" under the bank's app; the search keeps that app's card with the tool under it |

## Details

| | |
|---|---|
| Services the run starts | platform, agents and tools services on the scripted model, with a core-banking fake |
| Console script | `ui.mjs` beside this page |

### Preconditions


| Needs | How |
|---|---|
| PostgreSQL :5477 | `make db-up` |
| platform-service's dev seed | James Richardson (builder) and Maya Okafor (approver) on Operations, Nadia Petrov (approver) on Security, Priya Shah (admin), Sam Adeyemi (admin on Security, the only one who changes egress); password `northfield-demo` |
| The core-banking fake on https | the ui harness's `tools: { bank: 'core' }` (`services/tools-service/scripts/fake_bank`): an `X-Api-Key` header on most routes, an `api_key` query key on `get_statement`, holds that later reads return; key `dev-bank-key` |
| Agents granted from tools-service | the ui harness's `tools: { gateway: true }` |
| No model calls | the scripted model; a chat message `call <tool> <json>` calls that tool |

### What each layer proves, and where the rest is checked

| Behaviour | Layer | Where |
|---|---|---|
| A bank API reaches an agent, a read answers, a write is held for an approver, the log names who | ui, sdk, cli | steps 1 to 12 |
| Searching a tool's name finds its app; an app lists its own tools; adding all of them is one save; an app nobody has answers 404; a granted agent that was paused is still listed among the tools the agent holds | api | `api.py` checks 13 to 15 |
| The agent page lists its tools under their app with a count, and Add tools finds a tool through its app | ui | check 13 of `ui.mjs` |
| An operation nothing offers is refused at grant (400 `unknown_tool`), and a fixture-only tool is not offered | service test | `test_tool_ids_come_from_the_catalogue_listing` in `services/agents-service/tests/api/test_agent_registry.py` |
| Above the search threshold an agent is offered only its built-ins, finds a tool by searching, a found write still pauses and resumes, and a tool it is not granted is never found | service test | `test_only_builtins_offered_until_a_search`, `test_a_search_reveals_its_matches_for_the_next_step`, `test_a_found_gated_write_pauses_and_resumes` and `test_an_ungranted_name_is_refused` in `services/agents-service/tests/unit/test_tool_search_mode.py` |
| The apps the service knows stay listed while tools-service is down; connected, sign-in and not-added states, paging, another team's agent | service test | `services/agents-service/tests/api/test_tool_apps.py` (`test_the_apps_this_service_knows_are_listed_while_tools_service_is_down`) |
