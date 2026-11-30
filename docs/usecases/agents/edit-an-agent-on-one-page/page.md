# Edit an agent on one page

Status: current.

In this example we will write the brief of a card-dispute agent for a bank, save it, and ask what stops it from being published. It assumes a signed-in builder, and a team that has no workflow named `ghost_dispute`.

| Use case | |
|---|---|
| Id | `uc-948` |
| Area | Agents |
| Runs | api, Python, TypeScript, CLI; console steps in `ui.mjs` |
| Run it | `make usecase-test UC=uc-948` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A builder saves a brief of seven fields, reads the prompt it makes, and a waiting version is never edited in place | api | 1, 3, 4 | 4 |
| S2 | A developer saves the same brief through the Python and TypeScript SDKs and is told what blocks the publish | sdk | 1-2 | 2 |
| S3 | A developer does the same from a file with `opsai` | cli | 1-2 | 2 |
| S4 | A builder, a viewer and a member read the agent's page as designed for each of them | ui | 5-6 | 6 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| James Richardson, who writes the brief | Builder | the `builder` profile |
| Ravi Menon, who reads the page and changes nothing | Viewer | the console, as the viewer |
| Lena Brandt, who only chats | Member | the console, as the member |

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

builder = OpsAI(profile="builder")
brief = {
    "purpose": "Answers cardholders about disputes.",
    "goal": "Every dispute ends with a clear next step.",
    "howToAnswer": "Keep answers short and say what you checked.",
    "handOff": ["The cardholder asks for a person"],
    "examples": "Cardholder: Can I dispute a charge? You: Yes, tell me the date and the amount.",
    "never": ["Promise a refund before the review"],
    "success": ["The cardholder knows what happens next"],
}
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const builder = new OpsAI({ profile: 'builder' });
const brief = {
  purpose: 'Answers cardholders about disputes.',
  goal: 'Every dispute ends with a clear next step.',
  howToAnswer: 'Keep answers short and say what you checked.',
  handOff: ['The cardholder asks for a person'],
  examples: 'Cardholder: Can I dispute a charge? You: Yes, tell me the date and the amount.',
  never: ['Promise a refund before the review'],
  success: ['The cardholder knows what happens next'],
};
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
cat > dispute-desk.json <<'JSON'
{"name": "Dispute desk", "role": "Answers disputes",
 "brief": {"purpose": "Answers cardholders about disputes.",
  "goal": "Every dispute ends with a clear next step.",
  "howToAnswer": "Keep answers short and say what you checked.",
  "handOff": ["The cardholder asks for a person"],
  "examples": "Cardholder: Can I dispute a charge? You: Yes, tell me the date and the amount.",
  "never": ["Promise a refund before the review"],
  "success": ["The cardholder knows what happens next"]}}
JSON
sed 's/Dispute desk/Workflow desk/; s/Keep answers short and say what you checked./Start it with @workflow:ghost_dispute./' dispute-desk.json > workflow-desk.json
```

## Steps

### 1. Save a brief of seven fields

```python tab="Python" tab-group="language"
# The brief is the agent's prompt; every field must come back as it was written.
agent = builder.agents.apply({"name": "Dispute desk", "role": "Answers disputes", "brief": brief})
saved = builder.agents.get(agent["id"])
assert {key: saved["brief"][key] for key in brief} == brief
assert saved["promptMode"] == "brief"
```

```ts tab="TypeScript"
// The brief is the agent's prompt; every field must come back as it was written.
const agent = await builder.agents.apply({ name: 'Dispute desk', role: 'Answers disputes', brief });
const saved = await builder.agents.get(agent.id);
assert.deepEqual(Object.fromEntries(Object.keys(brief).map((key) => [key, saved.brief[key]])), brief);
assert.equal(saved.promptMode, 'brief');
```

```bash tab="CLI"
# The brief is the agent's prompt; every field must come back as it was written.
AGENT=$(opsai agents apply dispute-desk.json --json | jq -r .id)
opsai agents export "$AGENT" --json \
  | jq -e '.promptMode == "brief" and .brief.never == ["Promise a refund before the review"] and .brief.handOff == ["The cardholder asks for a person"] and (.brief.success | length) == 1'
```

Expected: the saved agent holds the seven fields, and its prompt is made from the brief.

### 2. Ask what stops the publish

```python tab="Python" tab-group="language"
# A brief that mentions a workflow the team lacks must be refused before a reviewer sees it.
mentions = {**brief, "howToAnswer": "Start it with @workflow:ghost_dispute."}
desk = builder.agents.apply({"name": "Workflow desk", "role": "Starts a workflow", "brief": mentions})
found = builder.agents.publish_check(desk["id"])
assert found["canRequest"] is False
assert {"code", "message"} <= set(found["blockers"][0])
```

```ts tab="TypeScript"
// A brief that mentions a workflow the team lacks must be refused before a reviewer sees it.
const mentions = { ...brief, howToAnswer: 'Start it with @workflow:ghost_dispute.' };
const desk = await builder.agents.apply({ name: 'Workflow desk', role: 'Starts a workflow', brief: mentions });
const found = await builder.agents.publishCheck(desk.id);
assert.equal(found.canRequest, false);
assert.ok(found.blockers[0].code && found.blockers[0].message);
```

```bash tab="CLI"
# A brief that mentions a workflow the team lacks must be refused before a reviewer sees it.
DESK=$(opsai agents apply workflow-desk.json --json | jq -r .id)
opsai agents publish-check "$DESK" --json \
  | jq -e '.canRequest == false and (.blockers[0] | has("code") and has("message"))'
```

Expected: `canRequest` is false and `blockers` holds one entry with a code and a message.

## Gaps

This page does not pass while a row here is open.

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|

## What proves it

> [!IMPORTANT]
> Step 2 fails when the publish check lets a brief that mentions a missing workflow through, or answers without the
> one blocker shape (a code and a message). Step 1 fails when any of the seven fields is changed on the way in.

## What each layer proves

| Check | Layer | Where |
|---|---|---|
| 1 A brief of seven fields saves and reads back the same | api, sdk, cli | `api.py` check 1; steps 1 above |
| 2 A mentioned workflow the team lacks blocks the publish, in the one blocker shape | api, sdk, cli | `api.py` check 2; steps 2 above |
| 3 The prompt the brief makes has its bands in order and Never last | api | `api.py` check 3 |
| 4 A waiting version names its review and is never edited in place; a save opens the next one; the request can be taken back and sent again | api | `api.py` check 4 |
| 5 The page reads as five bands with no identity box, saves as it is typed, shows a read-only prompt with Never last, keeps one header order, and does not scroll sideways at 390 | ui | `ui.mjs` check 5 |
| 6 A version sent for review can be taken back and sent again; a viewer reads the page with no Save and no Test; a member who only chats is told the page is not theirs | ui | `ui.mjs` check 6 |

## In the console

| # | Step | Expected |
|---|---|---|
| 1 | James presses New agent, names it and writes Job, How to answer and a Never line on the page | The page reads as Job, How to answer, Hand off when, Examples and Never; no success checks, no identity box; the header says Saved |
| 2 | He presses View prompt | The prompt is read-only and Never comes last |
| 3 | He requests a publish, then presses Withdraw | The version is a draft again and Send again is offered |
| 4 | Ravi opens the agent; Lena opens it too | Ravi sees the view only note, with no Save and no Test; Lena is told she has no access |

The old console script also checked each tab's own address, Compare as its own page, Cmd+S, Tools, Knowledge and Skills
as sections, the channel list of seven places, a skill's Insert menu and a viewer reading a version in review. Those
checks were dropped when the script moved onto the console only; they are tracked as card: to file.

## Details

| | |
|---|---|
| Services the run starts | platform, agents and models services on the scripted model |
