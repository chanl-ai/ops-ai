# Set up a new agent tab by tab and test it in chat

Status: draft. Id: `uc-agents-5`. Service: `agents-service`. Layers: ui.

Short title: Set up and test an agent

A builder makes a blank agent, asks it a question in the test chat, opens each of its nine tabs, changes its loop and
asks again. Every step is checked the way the builder sees it: the reply finishes and says what the agent does, no
reply is stopped, refused or left spinning, no tool is marked Gone, every tab fits a phone and no request fails.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A blank agent is made from the New agent page and opens on Instructions | ui | 1 | 1 |
| S2 | The test chat answers about the agent's role and the reply settles with no stopped or refused notice | ui | 2 | 2 |
| S3 | Each tab opens, shows its main part, has no Gone tool and fits at 390 | ui | 3-10 | 3-10 |
| S4 | The Single loop saves and the chat still answers after it | ui | 11-12 | 11, 12 |

## Preconditions

| Needs | How |
|---|---|
| The demo stack (default) | `make usecase-test UC=uc-agents-5 LAYER=ui` |
| A running console instead | `STG_ORIGIN`, `STG_EMAIL`, `STG_PASSWORD` set; the staging-host guard admits this machine's own stack and the one staging host |
| A visible browser | `WALK_HEADED=1`, and `WALK_SLOW_MS=250` to slow each action |

Each run makes one draft agent named `Walk check <time>` and leaves it. On a real model it costs two short replies.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | New agent, Start blank, name and role, Create | The page opens on Instructions; no 4xx or 5xx |
| 2 | Ask "what is your name and what do you do?" in the test chat | The reply finishes, settles within 5 s, names hours or branches, and shows no stopped, refused or failed notice |
| 3-10 | Open Tools, Knowledge, Loop, Helpers, Evals, Channels, Versions, Settings | Each address ends with the tab, its main part shows, no tool reads Gone, no sideways scroll at 390, no failed request |
| 11 | Loop tab, pick Single, Save | Save is enabled and the save returns no error |
| 12 | Ask "What can you help me with?" | A finished, settled reply with no notice |

## What proves it fails when it should

`docs/usecases/agents-service/scripts/prove-agent-walk-red.mjs` runs the same detectors where the fault is real:

| Detector | How it is made to fire | Last result |
|---|---|---|
| Gone tool | The seeded agent `ag_branch` lists tools its team can no longer use | Fired: three Gone tools |
| Stopped reply | A long question, then Stop while it streams | Fired: the stopped notice |
| Refused reply | `RED_QUESTION` set to a question the model refuses | Not yet run |

## Gaps

| Gap | card |
|---|---|
| After Stop, the reply keeps its spinner for 18 to 40 s before the stopped notice shows | card: bugs-agents |
