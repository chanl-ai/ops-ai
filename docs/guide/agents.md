# Agents

Status: current.

If your team handles requests that never follow the same steps twice, an agent can choose its own next step within limits you set. This page shows how to write, test, publish and schedule one.

An agent is a model with a brief, tools, knowledge, skills, helper agents, guardrails and a budget, and inside those
limits it chooses its own next step. You write it as a form in the console or as one file, and both save the same
draft. You can reach the published agent through chat or the API, and a workflow can call it with an agent step.

Give the agent a budget, approval on its writes and the documents it needs. Without them it has to guess, and a risk
review will stop any guess that changes a customer's account.

## Write and test your first agent

Save this as `agent.yaml`:

```yaml
name: Account opening helper
role: answer
instructions: Answer from these instructions only. Business accounts need two identity documents.
memory:
  enabled: false
```

Then save it as a draft and test it before anyone publishes it:

```bash
opsai agents validate agent.yaml
opsai agents apply agent.yaml                 # prints the agent's id
opsai agents test <agent-id> --message "What documents open a business account?"
```

The same agent opens under **Agent Builder › Agents** in the console, where its **Test** panel runs the same turn.
Add `apiVersion: ops.ai/v2` to the file to use the full agent spec, which also holds the loop, helper agents and test
cases ([The agent file](#the-agent-file)).

### Or start from a description

Describe the job and the platform drafts every part of the agent: instructions, the tools and knowledge bases that
fit, guardrails and test cases. It names only what you may use yourself; anything else is left out with a note, and
hooks, sandbox hosts and secrets, and the budget are never drafted. Nothing is saved until you apply the file.

```bash
opsai agents draft "Answer loan servicing questions and prepare payoff quotes." -o agent.yaml
opsai agents draft "..." --from agent.yaml --accept instructions --skip helpers --message "Add a refusal for investment advice" -o agent.yaml
opsai agents try -f agent.yaml --say "What is the payoff on loan 4471?"   # one turn; a write stops where it would ask for approval
opsai agents apply agent.yaml
```

In the console, **New agent** opens the same drafter as a chat. You describe the job and the chat drafts the agent part
by part. Each part has **Accept** and **Change**, **Try it** runs one test turn on the draft, and nothing is saved
until you press **Create agent**. **Start blank** asks for a name and a role, and **Upload spec** takes an agent file
and checks it before **Create agent** turns on. On a saved agent, **Draft part** on the Tools, Knowledge, Helpers and
Evals tabs drafts that part only, and **Accept** saves it without touching the others.

A revise keeps every part you `--accept` exactly as in the file and leaves every part you `--skip` empty. Each person
may draft 30 times an hour (`OPS_AGENTS_DRAFTS_PER_HOUR`); past that the command says when drafting returns. A draft
that reaches its step or cost limit still prints what was drafted and says it is partial. On an agent page, **Draft**
on the brief card uses the same drafter for the brief only. With no model for the builder configured
(`OPS_AGENTS_BUILDER_ALIAS`, alias `builder`), drafting answers that it is unavailable. The builder's model needs to be gpt-5.4-mini
or stronger; set that alias to such a model in your model settings. A draft takes about a minute.

## Parts of an agent

Rows marked planned are designed and not yet built.

| Part | What it does | Status |
|---|---|---|
| Instructions | What the agent is for and how it answers | built |
| Model | The model alias it runs on. Changing what an alias points at changes the model without changing the agent | built |
| Tools | Operations on your systems it may call. Each keeps its own approval setting, so a write can wait for a person ([Tools and apps](apps.md)) | built |
| Knowledge | Knowledge bases it may search; answers cite page and section ([Knowledge](knowledge.md)) | built |
| Skills | Reusable instructions it loads when a request matches; always-on skills are in every turn ([Step-by-step skills](examples/step-by-step-skills.md)) | built. Importing skills planned |
| Loop | How it works through a request: on its own, with a plan, or by handing the chat over | built. Two kinds planned |
| Helpers | Published agents it may call as a tool or hand the conversation to | built |
| Evals | Cases that must pass before a publish | built |
| Guardrails | Topics it must refuse, checked on the question and on the answer; the reply names the guardrail | built for blocked topics. Other kinds planned |
| Budget | The most model calls and tool calls in one turn; the reply says when it stopped | built |

## Edit an agent in the console

An agent opens on **Instructions**. Every tab saves the whole agent as one draft, and the **Test** panel beside it runs
the draft, so you can change a part and try it without leaving the page. When someone else saves the agent while you
edit, the page says **Someone else saved this agent** and offers to save your change on top of their version.

| Tab | What you do there |
|---|---|
| Instructions | Write the brief, with its sections and **View prompt** |
| Tools | Grant tools, grouped by app |
| Knowledge | Pick the knowledge bases it may search |
| Loop | Pick how the agent works through a request |
| Helpers | Add the agents it may call or hand the chat to |
| Evals | Write the cases a publish must pass. Shown when you may run evals |
| Channels | Choose where people reach it, and put it on a schedule |
| Versions | Compare drafts and published versions |
| Settings | Name, model, limits and memory |

### Discard a draft

When a change you saved turns out wrong, you can drop it and return to what is live.

<!-- site: steps -->
1. **Open the Versions tab** and choose the newest version. Its badge reads **Draft**.
2. **Press Discard draft** in the footer of the version list. The button shows only to a person who may change the
   agent, and only when a version is live to return to.
3. **Confirm.** The dialog names the draft and the live version, and says the live version is not touched. The draft is
   deleted for good.

The agent then shows the live version again. The draft's eval runs are deleted with it, and the live version's runs stay.
Once the draft is gone, you start a new one by editing the agent or restoring a published version.

If the newest version is the live one, there is no draft and no **Discard draft** button. The button is also off while
a publish request for the draft waits for review, and its tooltip says to withdraw the request first. The person who
sent the request presses **Withdraw** on the request's notice, and then the button works ([Publish an agent](#publish-an-agent)).

## Caller limits

On the **Settings** tab, **Caller limits** set what someone using the agent may change: a person in chat or a service
calling the API. Limits are saved with the version and approved in its publish review. Ops AI refuses any request
outside the limits and does not quietly adjust it to fit.

| Limit | What callers may do |
|---|---|
| **Models callers may choose** | Switch to any model you tick. The agent's own model is always ticked and is the default |
| **Callers may set temperature** | Pick a temperature between **Lowest** and **Highest**, from 0 to 2. When you switch it on, the range is 0 to 1, or 0 to the agent's own temperature when that is above 1, and **Default** is empty: the agent keeps its own temperature, or uses **Lowest** when it has none. Type a **Default** to set the agent's temperature; when you open the page again, **Default** shows the agent's temperature, and stays empty when it has none. **Lowest**, **Highest** and both budget numbers must hold a number before the page saves. Left off, callers cannot set one |
| **Budget per run** | Switch it on, then set **Default (USD)**, the budget a run gets, and **Ceiling (USD)**, the most a caller may set. Callers may lower the budget and cannot go above the ceiling |
| **Knowledge callers may choose from** | Narrow the run to some of the knowledge you allow. The agent's own knowledge is always allowed. In a chat, only a person whose role holds **knowledge.view** may choose. A Chat user gets the agent's own knowledge and is not told which bases that includes ([Choose the knowledge a chat searches](ops-assistant.md#choose-the-knowledge-a-chat-searches)) |
| **Tools callers may switch off** | Switch off any tool you tick. Callers never add a tool |
| **Callers may add instructions** | Add instructions after the agent's own, which they never replace |
| **A public widget key may** | Switch tools off, narrow knowledge, lower the budget, set an output schema or set variables. A public key never sets the model, the temperature or instructions |

With **Callers may set temperature** on, the agent's own model and every model a caller may switch to must accept the
default temperature. Some models accept none, such as GPT-5 and o3, so a save fails with `model_setting_invalid`, and the message names the
model and the setting. To fix it, switch the temperature limit off or untick the model. The agent's own model cannot be
unticked. A save skips models your gateway does not serve yet. A publish checks every model the agent allows and refuses
one the gateway does not serve with `unknown_model_alias`.

## Choose a loop

The loop decides how the agent works. Each reply records the mode it used, and the Test panel shows the plan with each
step's status, the helper that was asked and where the chat was handed over. A kind that this install cannot run is
shown with the reason.

| Loop | What the agent does | Use it for |
|---|---|---|
| Automatic | Decides as it goes whether a request needs a plan, a helper or nothing more. Plans before it changes data. The default | Most agents |
| Single step | Answers with its own tools only. It never plans and never asks another agent | A narrow agent whose requests are a lookup or one action |
| Plan, then carry out | Writes a plan, then works through it. Can show the plan and wait for a person to approve it | Requests that always take several steps |
| Supervisor | Plans and asks its helper agents, each answering on its own thread. Needs helpers | Requests that need several specialists |
| Hand-overs | Hands the conversation to another agent, with shared notes. Needs helpers | A chat that moves from intake to a desk |
| Checked answer | As automatic, and a model judges each answer against your rubric and sends it back when it falls short | Answers with a written quality bar |

Fixed workflow, which starts a published workflow as the reply, and Long running, which works in the background, are
listed on the Loop tab and cannot be chosen yet.

A helper is used in one of two ways, and the loop decides which. Automatic and Supervisor call a helper as a tool, and
Hand-overs hands the chat to it. The other loops run without helpers. An agent names at most 12 helpers, and each
helper runs with its own tools and permissions.

## The agent file

A file with `apiVersion: ops.ai/v2` holds the whole agent. Give the agent either `instructions` (plain text) or a `brief` (headed sections), not both. `opsai agents validate` lists every broken rule at its path,
and a file with a broken rule is refused with nothing saved. `opsai agents apply` creates the agent, or saves the file on the agent with the same id or name, and prints
`unchanged` when nothing differs. A file is refused when it names a field the spec does not have.

```yaml
apiVersion: ops.ai/v2
name: IT helpdesk
role: First line for staff IT requests. Fixes what it can and passes the rest to the right desk.
instructions: |
  Find out what is wrong in one or two questions. Never change group membership yourself.
loop:
  kind: swarm
  maxHandoffs: 4
agents:
  - { id: ag_access_requests, use: handoff }
toolIds: [itsm.search_tickets, itsm.create_ticket]
collections: [kb_it_runbooks]
evals:
  gate: { passRate: 0.90 }
  cases:
    - name: Locked account goes to the access desk
      say: I am locked out of my laptop.
      expect:
        handoff: ag_access_requests
    - name: Opening a ticket waits for a person
      say: Open a ticket to replace the toner in the third floor printer.
      expect:
        calls: [itsm.create_ticket]
        pausesFor: approval
```

A case checks one reply. These are the keys under `expect`:

| Key | Passes when |
|---|---|
| `calls`, `notCalls` | The agent called each tool listed, or none of them |
| `contains` | The reply holds each text listed |
| `refuses` | The agent refused |
| `output` | Each field of the typed answer equals its value |
| `mode` | Every mode the reply used is in the list: `direct`, `plan`, `helpers` or `sandbox` |
| `handoff` | The chat was handed to that agent |
| `pausesFor`, `pausesOn` | The reply paused for `approval`, `question` or `plan_review`, or for approval of a call to that tool. The call itself never runs |
| `maxCostUsd`, `maxSeconds` | The reply stayed within the cost and the time |
| `rubric` | A model judges the reply against the rubric. The judge runs only once the other checks pass |

`opsai agents loops` lists the loop kinds, and `opsai agents export <id>` writes a saved agent back as a file.

## Write the instructions as a brief

The agent page writes the prompt from headings, so each kind of instruction has one place. Job, How to answer,
Hand off when, Examples and Never are always there. How to answer holds what an answer includes and how it is
formatted; tone goes in its own section.

**Add section** opens a searchable list. Sections sit in groups (Voice and style, Context, Behaviour), each with an
example line, and one already added is greyed out and checked. The workspace decides what the list holds: Personality,
Tone, Environment, Context, Tool use, Error handling and Escalation wording to start, and a section you do not fill in
is left out of the prompt. Tone and Personality offer preset chips (Warm, Neutral, Formal, Concise, Plain-spoken):
pressing one writes its sentence into the section as ordinary text you can edit.
**Add custom section** asks for a name first and adds a heading of your own, up to five. A custom name cannot repeat
a heading the brief already has or another custom name, and it is marked prompt text only: nothing else reads it.
People who can only view an agent see the sections and no Add section or Remove controls.

An admin changes the list under Settings, Agent instructions: rename a section, move it up or down, hide it from Add
section, add one, and edit its hint, example line, menu group and presets, then Save. Reset to default puts the
first list back. Changing the list never rewrites an agent already saved; the new labels and order apply the next time
that agent's brief is saved. People without the settings manage right read the list and have no controls.

**View prompt** shows what the model receives, in this order: Who you are, Goal, Personality, Tone, Environment,
Context, How to answer, Tool use, Error handling, your own sections in the order you keep them, Hand off when,
Escalation wording, Examples, and Never last, when the list is the default; an admin's order replaces it. Escalation wording sits straight after Hand off when so the moment and
the words stay together, and Context sits straight after Environment. An agent saved before sections reads and runs
exactly as it did.

Sources for the headings (what each gave us):
- ElevenLabs, https://elevenlabs.io/docs/agents-platform/best-practices/prompting-guide: separate Personality, Environment, Tone, Goal, Tools, Error handling and Escalation sections; tone kept in one place.
- Vapi, https://docs.vapi.ai/prompting-guide: identity, response guidelines, context and examples that include an error case.
- OpenAI, https://developers.openai.com/api/docs/guides/prompt-engineering: identity, instructions, examples and context under markdown headers.

## Publish an agent

| Step | Command | What it does |
|---|---|---|
| Check | `opsai agents validate agent.yaml` | Checks the file and lists every problem |
| Save a draft | `opsai agents apply agent.yaml` | Creates the agent, saves a changed file as its draft, or prints `unchanged` |
| Compare | `opsai agents diff <id> -f agent.yaml` | Each field the file would change; `--against live` compares with the published version |
| Change a field | `opsai agents update <id> --instructions "..."` | A rename alone saves on the agent; any other field (`--role`, `--set collections='["kb_1"]'`) is written over its spec and saved as `apply` saves a file, listing each rule a refused spec breaks |
| Read back | `opsai agents export <id>` | The agent as a file, the same shape `apply` takes; `--format json` and `--version N` |
| Try the draft | `opsai agents test <id> --message "..."` | One test turn, as the Test panel runs it |
| Check the cases | `opsai agents eval <id>` | Runs the agent's saved cases on the newest version. Exit 0 when nothing blocks a publish, 1 when a blocking step failed, 2 when the run could not happen, which includes an agent with no saved cases (the message says so). `--cases file.yaml` scores the cases in a file and keeps nothing |
| See what blocks | `opsai agents publish-check <id>` | What stops the newest draft from publishing, each with its field |
| Publish | `opsai agents publish <id> --note "Ready"` | Runs the cases, then requests the publish. It prints `published`, or `waiting for review` when a second person must approve, and exits 3 with one line per problem when the cases or another rule block it. `--no-eval` requests the publish without running the cases |
| Pause | `opsai agents pause <id>` | Stops the published agent from answering |
| Chat | `opsai agents chat <id> --message "..."` | One message to the published agent |
| Run | `opsai agents run <id> --message "..." --mode wait` | Starts the published agent and waits; `--mode stream` streams the answer, `--mode background` returns at once |
| Look back | `opsai agents trace <id>` | The agent's recent runs |

Exit codes for `validate`, `apply` and `diff`: 1 the file fails a check, 2 the file is refused (each field's path is
printed), 3 someone saved the agent after your file was read (export again and reapply), 4 a service the agent uses is
down, 5 timed out. From the SDKs, that last-saved case raises `StaleBase`, which names the newer version.

A published version does not change. Editing makes a new draft, and a conversation already under way keeps the version
it started on.

From Python:

```python
from ops_ai import OpsAI

ops = OpsAI.from_login()
draft = ops.agents.apply("agent.yaml")
ops.agents.chat(draft["id"], "What documents open a business account?")
```

Python and TypeScript both call `ops.agents.eval(id, cases)`, which scores the cases you pass against the agent's newest
version. Without cases it runs the saved ones, as `opsai agents eval` does.

To stop a reply while it is still working, press **Stop** in the console chat, run
`opsai chat stop <thread> <run>`, or call `stop` on the SDK's `chat`. The reply makes no further tool call and shows as
stopped.

A background run lives in the program that started it and is lost if that program exits before the reply is on the
thread. `opsai agents run --mode background` exits as soon as it prints the ids, so its run is lost. Use background mode from a
program that keeps running. Runs that carry on without the caller are planned.

`ops.agents.schedule(id, message, due_at=...)` in Python, or `POST /v1/agents/{id}/jobs`, arms one run for a due time, and the
same key runs only once. The Python call's key is `job` unless you give one, so pass a new `key` for each run. On SQL
Server a later due time is refused for now, and a run without one starts at once. An agent
itself has no repeating schedule. To repeat, run it through a workflow
([Run an agent on a schedule](#run-an-agent-on-a-schedule)).

[Agent examples](examples/agents.md) shows each of these in Python, TypeScript and the command line.

## Agent or workflow

<!-- site: decision caption="Whether a piece of work is an agent in chat or a workflow" -->
- **Are the steps the same every time?**
  - **No, a person asks and the steps vary**: An agent in chat.
    - **Should it be able to start a governed process?**
      - **Yes**: Publish the workflow and give it to the agent as a tool.
      - **No**: The agent in chat is enough.
  - **Yes, with a record and a person deciding**: A workflow.
  - **Mostly, with one judgement in the middle**: A workflow with an Agent step; the step returns what the agent's output schema says.

When an agent drafts a write that needs approval, the chat shows Approve and Reject, and approving may ask for your
password again ([Human tasks and approvals](human-tasks.md)).

## Expected result

Your agent answers from its instructions and cites the page and section of your documents. A change that needs approval
waits for a person before it reaches your system. Your published version stays as it was while you edit the next one.

## Run an agent on a schedule

An agent runs on a schedule through a workflow with the agent as its step: from the agent's Channels tab, Schedule (Run on a schedule) makes that workflow and saves its schedule, and publishing it starts the runs. There is no separate schedule route for an agent, so a script makes the same workflow. The steps are in [Schedule a workflow or an agent](schedule-a-workflow.md#run-an-agent-on-a-schedule).

## Next

<!-- site: cards -->
- **[Build with Ops AI](build-with-ops-ai.md)**: Work through example agents, from one question to one that starts a workflow.
- **[Knowledge](knowledge.md)**: Give the agent your team's documents.
- **[Tools and apps](apps.md)**: Let the agent read and change your systems.
- **[Chat and channels](ops-assistant.md)**: See where people talk to it.
