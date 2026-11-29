# Agents

Status: current.

## Some work never follows the same steps twice

A staff member asks a question, or a request needs a few lookups before anyone knows what to do. A fixed script cannot
cover that, and a loose chatbot with no limits cannot be trusted near a customer's account. Without something in
between, the team keeps answering the same questions by hand.

An agent is a model with instructions, tools, knowledge, skills, guardrails and a budget, and inside those limits it
chooses its own next step. You can reach it through chat or the API, and a workflow can call it with an agent step. If you give an agent no budget, no approval on its writes and no access to your documents, it has to guess. A risk
review will stop a guess that changes a customer's account.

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

The same agent opens under **Build › Agents** in the console, where its **Test** panel runs the same turn.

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

A revise keeps every part you `--accept` exactly as in the file and leaves every part you `--skip` empty. Each person
may draft 30 times an hour (`OPS_AGENTS_DRAFTS_PER_HOUR`); past that the command says when drafting returns. A draft
that reaches its step or cost limit still prints what was drafted and says it is partial. On an agent page, **Draft**
on the brief card uses the same drafter for the brief only. With no model for the builder configured
(`OPS_AGENTS_BUILDER_ALIAS`, alias `builder`), drafting answers that it is unavailable. The builder's model needs to be gpt-5-mini
or stronger; on a local stack, `ALIAS=builder MODEL=gpt-5-mini make demo-model` sets it. A draft takes about a minute.

## What an agent is made of

Rows marked planned are designed and not yet built.

| Part | What it does | Status |
|---|---|---|
| Instructions | What the agent is for and how it answers | built |
| Model | The model alias it runs on. Changing what an alias points at changes the model without changing the agent | built |
| Tools | Operations on your systems it may call. Each keeps its own approval setting, so a write can wait for a person ([Tools and apps](apps.md)) | built |
| Knowledge | Knowledge bases it may search; answers cite page and section ([Knowledge](knowledge.md)) | built |
| Skills | Reusable instructions it loads when a request matches; always-on skills are in every turn | built. Skill tests, generation and import planned |
| Guardrails | Topics it must refuse, checked on the question and on the answer; the reply names the guardrail | built for blocked topics. Other kinds planned |
| Budget | The most model calls and tool calls in one turn; the reply says when it stopped | built |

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

## From draft to published agent

| Step | Command | What it does |
|---|---|---|
| Check | `opsai agents validate agent.yaml` | Checks the file and lists every problem |
| Save a draft | `opsai agents apply agent.yaml` | Creates the agent, saves a changed file as its draft, or prints `unchanged` |
| Compare | `opsai agents diff <id> -f agent.yaml` | Each field the file would change; `--against live` compares with the published version |
| Change a field | `opsai agents update <id> --instructions "..."` | A rename alone saves on the agent; any other field (`--role`, `--set collections='["kb_1"]'`) is written over its spec and saved as `apply` saves a file, listing each rule a refused spec breaks |
| Read back | `opsai agents export <id>` | The agent as a file, the same shape `apply` takes; `--format json` and `--version N` |
| Try the draft | `opsai agents test <id> --message "..."` | One test turn, as the Test panel runs it |
| Publish | `opsai agents publish <id> --note "Ready"` | Requests the publish. A second person reviews it unless the team's publish policy says otherwise |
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

ops = OpsAI()
draft = ops.agents.apply("agent.yaml")
ops.agents.chat(draft["id"], "What documents open a business account?")
```

`ops.agents.eval(id, cases)` scores a set of cases against a published agent from Python. An `opsai agents eval` command,
and the run and eval methods in the TypeScript SDK, are planned.

A background run lives in the program that started it and is lost if that program exits before the reply is on the
thread. `opsai agents run --mode background` exits as soon as it prints the ids, so its run is lost. Use background mode from a
program that keeps running. Runs that carry on without the caller are planned.

`ops.agents.schedule(id, message, due_at=...)` arms one run for a due time, and the same key runs only once. Repeating schedules
are planned.

[Agent examples](examples/agents.md) shows each of these in Python, TypeScript and the command line.

## Choosing between an agent and a workflow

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

## What success looks like

Your agent answers from its instructions and cites the page and section of your documents. A change that needs approval
waits for a person before it reaches your system. Your published version stays as it was while you edit the next one.

## Run an agent on a schedule

An agent runs on a schedule through a workflow with the agent as its step: from the agent's Channels tab, Schedule (Run on a schedule) makes that workflow and saves its schedule, and publishing it starts the runs. There is no separate schedule route for an agent, so a script makes the same workflow. The steps are in [Schedule a workflow or an agent](schedule-a-workflow.md#run-an-agent-on-a-schedule).

## Next

<!-- site: cards -->
- **[Build with Ops AI](build-with-ops-ai.md)**: work through example agents, from one question to one that starts a workflow.
- **[Knowledge](knowledge.md)**: give the agent your team's documents.
- **[Tools and apps](apps.md)**: let the agent read and change your systems.
- **[Chat and channels](ops-assistant.md)**: see where people talk to it.
