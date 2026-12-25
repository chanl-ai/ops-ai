# Set up a new agent tab by tab and test it in chat

Status: passing. Id: `uc-agents-5`. Service: `agents-service`. Layers: ui.

Short title: Set up and test an agent

A builder makes a blank agent, asks it a question in the test chat, opens each of its nine tabs, changes its loop and
asks again. The agent is then published and a chat embed named Help site answers from it: the agent's page refuses the
delete and says why, in the menu and in the Danger zone, until the embed is retired; then the builder deletes the agent.
Every step is checked the way the builder sees it: the newest reply finishes with some text, no reply is stopped,
refused or left spinning, no tool is marked Gone, every tab fits a phone and no request fails. Whether the reply says
what the agent does needs a real model; the scripted model, which every hosted run uses, answers with one line that
names the agent and echoes the first 12 words of the question.

## Stories

| # | Story | Layer | Steps | Proved by |
|---|---|---|---|---|
| S1 | A blank agent is made from the New agent page and opens on Instructions | ui | 1 | 1 |
| S2 | The test chat answers, about the agent's role on a real model, and the reply settles with no stopped or refused notice | ui | 2 | 2 |
| S3 | Each tab opens, shows its main part, has no Gone tool and fits at 390 | ui | 3-10 | 10 |
| S4 | The Single loop saves and the chat still answers after it | ui | 11-12 | 12 |
| S5 | A published agent a chat embed answers from cannot be deleted: its menu and Danger zone name the embed, at 1440 and 390 | ui | 14 | 14 |
| S6 | With the embed retired the agent is deleted from its page, leaves the Agents list and takes its own workflow with it, even when an earlier step failed | ui | 15 | 15 |

## Preconditions

| Needs | How |
|---|---|
| The demo stack (default) | `make usecase-test UC=uc-agents-5 LAYER=ui` |
| A running console instead | `STG_ORIGIN`, `STG_EMAIL`, `STG_PASSWORD` set; the staging-host guard admits this machine's own stack and the one staging host |
| A real model, to judge the reply on the agent's role | A running console as above, and `APPROVED_REAL_CALLS=<n>`: the runner keeps model keys out of a run unless the owner approved real calls, so without it the role is not judged |
| A visible browser | `WALK_HEADED=1`, and `WALK_SLOW_MS=250` to slow each action |

Each run makes one agent named `Walk check <time>`, publishes it and adds one chat embed named Help site, then retires
the embed and deletes the agent at the end, also when a step fails. The retired embed stays in the team's Channels
list, since a retired embed is not deleted. Step 14 publishes through the service's publish request, which the demo stack
approves by itself; a running console where a second person must approve leaves step 14 red with the request's answer
in its detail. With a real model the run costs two short replies.

## Steps and expected results

| # | Step | Expected |
|---|---|---|
| 1 | New agent, Start blank, name and role, Create | The page opens on Instructions; no 4xx or 5xx |
| 2 | Ask "what is your name and what do you do?" in the test chat | The newest reply finishes, settles within 5 s, has some text and shows no stopped, refused or failed notice. With a real model it also names hours or branches; the scripted model's reply only names the agent and echoes the question, so that part is not judged without one and the run prints a SKIP line |
| 3-10 | Open Tools, Knowledge, Loop, Helpers, Evals, Channels, Versions, Settings | Each address ends with the tab, its main part shows, no tool reads Gone, no sideways scroll at 390, no failed request |
| 11 | Loop tab, pick Single, Save | Save is enabled and the save returns no error |
| 12 | Ask "What can you help me with?" | A finished, settled reply with some text and no notice; a failed check shows the reply's text |
| 13 | Read the page errors seen at sign-in | None |
| 14 | Leave the agent's page for the Agents list, publish the agent and add a chat embed named Help site through the API, open Settings, then More actions | More actions shows Delete agent off with the reason "Answers a chat embed". The Danger zone says "The chat embed Help site answers from it. Retire it on Channels first." and its Delete is off. At 390 the same Danger zone text shows inside the page with Delete still off. The agent's own workflow, `agent:<id>`, exists |
| 15 | Retire the embed through the API, then More actions, Delete agent, type the agent's name, Delete | The page returns to the Agents list, which has no row for the agent; the service's list does not hold it and its `agent:<id>` workflow is gone |

## Skipped steps

Step 2 prints SKIP when the run has no real model: the demo stack and every hosted run use the scripted model, so the
role is never judged there, and the step still checks that the reply finishes with text. A SKIP fails the run unless
this table names the layer, so the ui layer passes with that one judgement not made.

| Run | |
|---|---|
| Skippable layers | ui |

## What proves it fails when it should

`docs/usecases/agents-service/scripts/prove-agent-walk-red.mjs` runs the same detectors where the fault is real. It
starts the demo stack, or walks a running console (`STG_ORIGIN`) given a second person to approve a tool module
(`RED_APPROVER_EMAIL`, `RED_APPROVER_PASSWORD`) and a Security admin (`RED_SECURITY_EMAIL`, `RED_SECURITY_PASSWORD`).

| Detector | How it is made to fire | Last result |
|---|---|---|
| Gone tool | The script publishes a one-read tool module, grants it to a new agent and deletes the module, so the agent lists a tool its team can no longer use; the agent, module and egress host are removed at the end. A seeded agent cannot serve, since a seed that gives it working tools leaves nothing to find | Fired: the Gone row names the retired tool |
| Stopped reply | A long question, then Stop while it streams | Fired: the stopped notice |
| Refused reply | `RED_QUESTION` set to a question the model refuses | Not yet run |

## Gaps

| Gap |
|---|
| After Stop, the reply keeps its spinner for 18 to 40 s before the stopped notice shows |
