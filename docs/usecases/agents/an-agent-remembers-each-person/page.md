# An agent remembers each person

Status: current.

In this example we will tell the Branch Concierge a banker's timezone, see that the Card Dispute Resolver knows it too,
correct it, export it and forget it. It assumes the sample team's agents with memory on (the default), and two bankers
in the same team.

| Use case | |
|---|---|
| Id | `uc-135` |
| Area | Agents |
| Runs | Python, TypeScript, CLI; the console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-135` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | What a person tells one agent, the team's other agents know, and no one else does | sdk | 1-3 | 3 |
| S2 | A person corrects, exports and forgets what an agent kept | sdk | 4-6 | 6 |
| S3 | The same in the command line, which cannot correct yet | cli | 1-3, 5-6 | 6 |
| S4 | In the chat the reply says what it saved, and What I remember corrects, exports and forgets it | ui | 8-12 | 12 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| Maya Okafor, a branch banker who tells the agents about herself | Builder | the `maya` profile |
| James Richardson, a colleague in the same team | Builder | the `james` profile |

The run uses the sample team's agents on a scripted model: it reads "Remember that my timezone is ..." and "My timezone is ..." as memories and answers
`call search_memory {...}` by searching it. No model provider is called.

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

maya = OpsAI(profile="maya")
james = OpsAI(profile="james")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const maya = new OpsAI({ profile: 'maya' });
const james = new OpsAI({ profile: 'james' });
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=maya
```

## Steps

### 1. Tell the Branch Concierge her timezone

```python tab="Python" tab-group="language"
# The reply lists what it saved, so Maya never has to guess what the agent keeps.
agents = {a["name"]: a["id"] for a in maya.chat.agents()}
thread = maya.chat.start(agents["Branch Concierge"])
reply = list(maya.chat.say(thread["id"], "Remember that my timezone is Eastern."))
saved = [m for e in reply if e["type"] == "done" for m in e["message"].get("remembered") or []]
assert [m["value"] for m in saved] == ["Eastern"]
```

```ts tab="TypeScript"
// The reply lists what it saved, so Maya never has to guess what the agent keeps.
const agents = Object.fromEntries((await maya.chat.agents()).map((a: { name: string; id: string }) => [a.name, a.id]));
const thread = await maya.chat.start(agents['Branch Concierge']);
const reply = await maya.chat.say(thread.id, 'Remember that my timezone is Eastern.');
const saved = reply.filter((e: { type: string }) => e.type === 'done').flatMap((e: { message: { remembered?: { value: string }[] } }) => e.message.remembered ?? []);
assert.deepEqual(saved.map((m: { value: string }) => m.value), ['Eastern']);
```

```bash tab="CLI"
# The reply lists what it saved, so Maya never has to guess what the agent keeps.
opsai chat say --agent "Branch Concierge" -m "Remember that my timezone is Eastern." > /dev/null
opsai memories list --agent "Branch Concierge" --json  | jq -e 'length == 1 and .[0].value == "Eastern"'
```

Expected: one memory, Eastern.

### 2. The Card Dispute Resolver knows it too

```python tab="Python" tab-group="language"
# Memory belongs to the person and the team, so a second agent finds it without being told again.
thread = maya.chat.start(agents["Card Dispute Resolver"])
found = list(maya.chat.say(thread["id"], 'call search_memory {"query": "timezone"}'))
assert "Eastern" in str([e["call"].get("output") for e in found if e["type"] == "tool_end"]), found
```

```ts tab="TypeScript"
// Memory belongs to the person and the team, so a second agent finds it without being told again.
const second = await maya.chat.start(agents['Card Dispute Resolver']);
const found = await maya.chat.say(second.id, 'call search_memory {"query": "timezone"}');
assert.ok(JSON.stringify(found.filter((e: { type: string }) => e.type === 'tool_end').map((e: { call: { output: unknown } }) => e.call.output)).includes('Eastern'));
```

```bash tab="CLI"
# Memory belongs to the person and the team, so a second agent finds it without being told again.
found=$(opsai chat say --agent "Card Dispute Resolver" -m 'call search_memory {"query": "timezone"}')
grep -q Eastern <<<"$found"
```

Expected: the search names Eastern.

### 3. A colleague sees none of it

```python tab="Python" tab-group="language"
# What an agent learns about Maya is hers: James's own list holds nothing of it.
mine = maya.raw.agents.memory_list_memories(agent_id=agents["Branch Concierge"])["data"]
assert [m["value"] for m in mine] == ["Eastern"]
assert james.raw.agents.memory_list_memories()["data"] == []
```

```ts tab="TypeScript"
// What an agent learns about Maya is hers: James's own list holds nothing of it.
const mine = (await maya.raw.agents.memory_list_memories({ query: { agentId: agents['Branch Concierge'] } })) as { data: { id: string; value: string }[] };
assert.deepEqual(mine.data.map((m) => m.value), ['Eastern']);
assert.deepEqual(((await james.raw.agents.memory_list_memories({})) as { data: unknown[] }).data, []);
```

```bash tab="CLI"
# What an agent learns about Maya is hers: James's own list holds nothing of it.
opsai memories list --json | jq -e 'length == 1'
test "$(OPS_PROFILE=james opsai memories list --json | jq length)" = 0
```

Expected: Maya's list holds Eastern; James's holds nothing.

### 4. She corrects it

```python tab="Python" tab-group="language"
# A correction replaces the value and is kept as hers, not the agent's guess.
fixed = maya.raw.agents.memory_correct_memory(mine[0]["id"], {"value": "Pacific"})
assert (fixed["value"], fixed["source"]) == ("Pacific", "person")
```

```ts tab="TypeScript"
// A correction replaces the value and is kept as hers, not the agent's guess.
const fixed = (await maya.raw.agents.memory_correct_memory({ path: { memory_id: mine.data[0].id }, body: { value: 'Pacific' } })) as { id: string; value: string; source: string };
assert.deepEqual([fixed.value, fixed.source], ['Pacific', 'person']);
```

```bash tab="CLI"
# opsai memories has no correct verb yet (see Gaps); the memory is still Eastern here.
opsai memories list --json | jq -e '.[0].value == "Eastern"'
```

Expected: the memory now reads Pacific, marked as hers.

### 5. She exports everything the agents keep

```python tab="Python" tab-group="language"
# The export is the person's copy: the memory and the history of its change.
export = maya.raw.agents.memory_export_memories()
assert any(m["value"] == "Pacific" for m in export["memories"])
assert "correct" in [a["action"] for a in export["audit"]]
```

```ts tab="TypeScript"
// The export is the person's copy: the memory and the history of its change.
const exported = (await maya.raw.agents.memory_export_memories({})) as { memories: { value: string }[]; audit: { action: string }[] };
assert.ok(exported.memories.some((m) => m.value === 'Pacific'));
assert.ok(exported.audit.some((a) => a.action === 'correct'));
```

```bash tab="CLI"
# The export is the person's copy of everything the agents keep.
opsai memories export | jq -e '.memories | length == 1'
```

Expected: the export holds the memory, and its history holds the correction.

### 6. She forgets it

```python tab="Python" tab-group="language"
# A correction makes a new version, so the forget names the corrected memory; it takes effect at once.
maya.raw.agents.memory_forget_memory(fixed["id"])
assert maya.raw.agents.memory_list_memories()["data"] == []
```

```ts tab="TypeScript"
// A correction makes a new version, so the forget names the corrected memory; it takes effect at once.
await maya.raw.agents.memory_forget_memory({ path: { memory_id: fixed.id } });
assert.deepEqual(((await maya.raw.agents.memory_list_memories({})) as { data: unknown[] }).data, []);
```

```bash tab="CLI"
# A forget takes effect at once: the list is empty afterwards.
opsai memories forget "$(opsai memories list --json | jq -r '.[0].id')"
test "$(opsai memories list --json | jq length)" = 0
```

Expected: nothing is remembered.

## Gaps

- `opsai memories` has no verb to correct a memory, so the command-line tab skips step 4. card: to file
- The SDK's `memory_*` calls are the generated operations; there is no `memories` noun with list, correct, export and
  forget beside `chat`. card: to file

## What proves it

Step 3 fails when James's list holds Maya's memory or the second agent cannot find it. Step 6 fails when a forget leaves
the memory listed. Step 4 fails when a correction keeps the old value.

Taking a memory back (undo within 30 days, erase), a change replacing or being asked about, "remember that", and what
another team sees are service tests, not repeated here: `test_a_memory_follows_its_person_in_the_team`,
`test_a_forget_is_undone_within_its_grace_and_not_after`, `test_erase_removes_a_memory_and_its_earlier_versions_at_once`,
`test_undo_takes_back_what_a_reply_just_remembered`, `test_saying_it_again_confirms_instead_of_saving_twice`,
`test_a_changed_value_waits_and_a_yes_replaces_the_memory_keeping_its_history` and
`test_recall_reads_only_the_acting_team_even_with_no_team_on_the_caller`, all in
`services/agents-service/tests/api/test_memory.py`.

## In the console

| # | Step | Expected |
|---|---|---|
| 8 | James sends "Remember that my timezone is Eastern." to the Branch Concierge | Under the reply: "Remembered: Eastern" |
| 9 | He reloads and opens What I remember from that line | The sheet lists timezone: Eastern |
| 10 | He corrects it to Pacific | The row shows Pacific, marked Corrected by you |
| 11 | He exports | my-memories.json holds the memory and the correction in its history |
| 12 | He forgets it | The sheet says nothing is remembered |

## Details

| | |
|---|---|
| Services the run starts | platform, models, tools and agents services on the scripted model, with the dev seed's agents |
| Replaces | uc-134 and uc-561: their steps are 1-6 here and the service tests above; `agents-service/scripts/test-uc-134-api.py`, `test-uc-561-api.py`, `test-uc-135-ui.mjs` |
