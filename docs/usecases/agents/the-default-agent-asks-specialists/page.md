# The default agent asks specialists

Status: current.

In this example we will start a chat on a bank's default agent without choosing one, have it ask the Card Dispute
Resolver, and hand the chat to that specialist and back. It assumes the sample team, whose agents include a Branch
Concierge and a Card Dispute Resolver, an admin who sets the default and a builder who chats.

| Use case | |
|---|---|
| Id | `uc-128` |
| Area | Agents |
| Runs | Python and TypeScript for the ask; api and ui for setting the default and the handover |
| Run it | `make usecase-test UC=uc-128` |

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A chat started with no agent runs on the team's default, which asks a specialist that answers with its own turn | sdk | 1-2 | 2 |
| S2 | An admin sets the default, a builder may not, and a chat can be handed to a specialist and back | api | 3-5 | 5 |
| S3 | In the console the admin makes an agent the default and a person hands the chat over with @ and back | ui | 6-10 | 10 |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| A branch banker who chats with the default | Builder | the `builder` profile |
| The team admin who chooses the default, in the api and console layers | Admin | the `admin` role, Priya Shah |

The run uses the sample team's agents on a scripted model: `call agent__ag_dispute {...}` makes the default call that
specialist. No model provider is called by the api layer.

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI

banker = OpsAI(profile="builder")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const banker = new OpsAI({ profile: 'builder' });
```

## Steps

### 1. Start a chat with no agent

```python tab="Python" tab-group="language"
# A person who does not choose an agent still gets the team's own, so nobody has to pick the right one first.
thread = banker.chat.start()
assert thread["agentName"] == "Ops Assistant"
```

```ts tab="TypeScript"
// A person who does not choose an agent still gets the team's own, so nobody has to pick the right one first.
const thread = await banker.chat.start();
assert.equal(thread.agentName, 'Ops Assistant');
```

Expected: the chat is on the team's Ops Assistant, the team's default until an admin chooses another.

### 2. The default asks the Card Dispute Resolver

```python tab="Python" tab-group="language"
# The specialist answers with its own turn, run for the person, so the default need not know the answer.
ask = 'call agent__ag_dispute {"question": "Can I dispute a card charge?"}'
events = list(banker.chat.say(thread["id"], ask))
asked = [(e["call"]["name"], e["call"]["output"]["status"], e["call"]["output"]["agentName"]) for e in events if e["type"] == "tool_end"]
assert asked == [("agent__ag_dispute", "answered", "Card Dispute Resolver")]
```

```ts tab="TypeScript"
// The specialist answers with its own turn, run for the person, so the default need not know the answer.
const events = await banker.chat.say(thread.id, 'call agent__ag_dispute {"question": "Can I dispute a card charge?"}');
const asked = events.filter((e: { type: string }) => e.type === 'tool_end').map((e: { call: { name: string; output: { status: string; agentName: string } } }) => [e.call.name, e.call.output.status, e.call.output.agentName]);
assert.deepEqual(asked, [['agent__ag_dispute', 'answered', 'Card Dispute Resolver']]);
```

Expected: one call to `agent__ag_dispute`, answered by the Card Dispute Resolver.

## What the api layer checks

| # | Step | Expected |
|---|---|---|
| 3 | The builder's `GET /v1/chat/default-agent`, then `PUT /v1/chat/default-agent` with a published agent | `canChange` is false; the PUT is a 403 |
| 4 | The admin's `PUT /v1/chat/default-agent`, then the builder's `POST /chat/threads` with no agent | 200; the chat is on that agent |
| 5 | `PATCH /chat/threads/{id}` with a second agent, then with the first | On the second with `startAgentId` naming the first; then back with `startAgentId` empty |

## Gaps

- The Python and TypeScript SDKs and the `opsai` command read the default agent but cannot set it or hand a chat to
  another agent, so steps 3 to 5 have no tab. card: to file
- The command line has no tab here: `opsai chat say` asks the default, but `opsai chat` cannot read the team's default agent, so step 1 has no CLI form. card: to file

## What proves it

Step 2 fails when the default does not ask the specialist or the specialist does not answer. Step 5 fails when a handed-over
chat keeps no start agent or Back does not clear it. Step 3 fails when a builder's PUT is not a 403.

What the default may ask, and the budget a chain spends, are service tests: the default asks only specialists the person
may chat with, as that person (`test_the_default_asks_only_specialists_the_person_may_chat_with_and_as_that_person`),
a run with no person (`test_a_run_with_no_person_reaches_only_its_own_teams_agents_and_workflows`), the shared cap
(`test_a_specialist_spends_the_callers_budget_and_stops_when_it_is_spent`,
`test_a_specialist_makes_no_model_call_past_the_chains_budget_and_the_asking_agent_closes_once`), a draft grant in the Test
panel (`test_a_specialist_granted_on_the_draft_answers_in_the_test_panel_and_not_in_chat`) and a chat starting only on a live
default (`test_a_chat_without_an_agent_starts_only_on_a_live_default_of_the_team`), in
`services/agents-service/tests/api/test_team_default_agent.py` and `test_test_thread_chains.py`.

## In the console

| # | Step | Expected |
|---|---|---|
| 6 | James, a builder, opens Settings, General | The default agent control is off and says a team admin changes it |
| 7 | Priya, the admin, chooses Make default on Branch Concierge in Agents and confirms | The dialog asks "Make Branch Concierge the default for ...?"; the row shows Default |
| 8 | She opens New chat | Branch Concierge is chosen for her |
| 9 | In the chat she types @Card and picks Card Dispute Resolver | The notice says she is talking to Card Dispute Resolver, with Back to Branch Concierge |
| 10 | She sends a message, then Back | The reply is credited to Card Dispute Resolver; the notice goes away |

## Details

| | |
|---|---|
| Runs on | api: the sample team on the running stack, as `builder` and `admin`; ui: the console on its own stack |
| Replaces | `agents-service/scripts/test-uc-128-api.py` and `test-uc-128-ui.mjs`; their step 6 (no agent id in the default path) is `test_a_chat_without_an_agent_starts_only_on_a_live_default_of_the_team` |
