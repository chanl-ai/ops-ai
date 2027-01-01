# The agent harness

Status: current for the parts marked built, read from the code on 2026-12-29. Planned parts are proposals and are not in
use; no reply takes words sent while it runs.

The harness is everything around the model that turns a message into a safe, finished reply. It decides what the model
is sent, runs the tools the model asks for, stops for approvals, applies limits and keeps the record.

## Summary

| | |
|---|---|
| Decision | Keep one harness, in the package `packages/ops_agent_kernel` (called the kernel below), and give each job in it one owner. Change its core only where a setting, a tool, a skill or a package cannot do the job |
| Why one | Chat, helper agents and workflow steps then share the same rights, approvals, limits and record. A second harness would need each of them built and tested again |
| Next | Four core changes, in this order: words sent mid-reply reach that reply; rules about model providers move to models-service; one place builds every model request within a size limit; an admin can follow a reply from start to end |
| Who does what | The harness maintainers write one plan for each change. An architect reviews it, and a change to the core gets its own yes before code |
| To decide now | Nothing. The open tests are [listed below](#open) |
| What would change this | A loop library that keeps a paused run in our own database and accepts our approval rules would make most of our driver unnecessary |

## How it works today

One reply is one call of `run_turn` in the kernel. The kernel keeps nothing between replies, so after a restart another
server can continue from the database.

The step-by-step cycle of asking the model, running tools and asking again is the loop. It comes from a library, Strands.
Our code that drives the library is the driver.

```mermaid
sequenceDiagram
  autonumber
  participant P as Person
  participant A as agents-service
  participant K as Harness (kernel)
  participant L as Strands loop
  participant M as models-service
  participant T as tools-service
  P->>A: Message
  A->>A: Check the person may use the agent, read the stored conversation
  A->>K: One turn: settings, tools, earlier messages, the new message
  K->>K: Build the instructions and the history
  loop until the answer, a pause or a limit
    K->>L: Next step
    L->>M: Model call, with a budget and a replay key
    M-->>L: Words, or tool calls
    L->>K: Run this call?
    K->>T: The call, with a key that stops it running twice
    T-->>K: The result, or needs a person's approval
  end
  K->>K: Check the answer and mask personal data
  K-->>A: Events, then the finished turn
  A-->>P: The reply, and it is stored
```

The [runtime page](runtime.md) holds the detail of a turn, a run and step-by-step skills.
[Agent guardrails](agent-guardrails.md) holds what an agent is held to, and
[human in the loop](human-in-the-loop.md) holds approvals.

## Parts and where they live

| Job | Home in the code | Status |
|---|---|---|
| Keep the conversation | agents-service: the conversation's event log and the messages built from it | Built |
| Choose what the model is sent | `chat_history.py` in agents-service picks earlier messages; `turn_requests.py` there writes the turn, and `context.py` in the kernel builds every model request | Partial: several places, limits counted in characters |
| Drive the steps | The Strands driver, `strands_loop/driver.py`, behind `contract.py` | Built |
| Run a tool call | `tool_runner.py`: rights, plan first, repeats, lookups already made, budget, the key against a second run, approval | Built |
| Reach a model | models-service, by a model name the installation defines (an alias) | Partial: some provider rules are still in the kernel |
| Stop, limits and the closing answer | The kernel | Built |
| Take words sent while a reply runs | The kernel: the port `KernelPorts.joins` (`JoinPort`), its rules in `joining.py`, and the hook `_Words` in `strands_loop/driver.py` | Built, not in use: no caller gives the port, so such words wait for the next message |
| Plans, helpers, hand-overs | The kernel and agents-service ([loop kinds](../design/agents-v2/automatic-mode-and-loop-kinds.md)) | Built |
| Skills and step-by-step skills | The kernel ([runtime](runtime.md#skills-that-run-step-by-step)) | Built |
| Memory of a person | agents-service ([overview](../services/agents-service/overview.md)) | Partial: one person's memories; team memory is not built |
| Follow a reply from start to end | The run journal, the call logs, and the loop's steps as spans at a collector the installation names ([operations](operations.md#spans-to-a-collector)) | Partial: a span names no conversation or run, and approval waits have none |

## Boundaries

The harness sits between a caller and the services it needs. It reaches each service through a small interface the caller
supplies, called a port. Imports point inward (`LY1`), and outside systems stay behind a port (`LY9`).

```mermaid
flowchart LR
  subgraph AS[agents-service]
    CH[Chat and helper replies]
    WS[Workflow agent steps]
    AD[Adapters for the ports]
  end
  subgraph K[ops_agent_kernel]
    TU[Turn: context, tools, skills, checks]
    CO[Loop contract]
    DR[Strands driver]
  end
  CH --> TU
  WS --> TU
  AD -. implements the ports .-> TU
  TU --> CO
  DR --> CO
  DR --> ST[Strands library]
  AD --> MS[models-service]
  AD --> TS[tools-service]
  AD --> KB[kb-service]
  MS --> LL[LiteLLM and provider clients]
```

| Boundary | Rule | Check |
|---|---|---|
| The loop library | Only `ops_agent_kernel.strands_loop` imports Strands | `strands-only-in-its-adapter` in `.importlinter` |
| The database | The kernel has none; the caller stores and reads | `ops_agent_kernel/CLAUDE.md` |
| Outside systems | In every shipped layout, model calls leave through models-service and tool calls through tools-service (`SC1`) | [Security standards](standards/security.md) |
| Agent settings and the harness | An agent's definition is data with versions; the harness reads it and never writes it | [Agent spec file](../design/agents-v2/agent-spec-file.md) |

### What the model decides and what code decides

| The model decides | Code decides |
|---|---|
| Which offered tool to call, and its arguments | Which tools are offered, and whether this call may run |
| Which skill fits the request | Whether a skill step passed its rule, and what follows when it did not |
| The words of the answer | Whether the answer passes the end check, and what is masked in it |
| Whether to ask a helper | Which helpers this person may reach, and the budget they spend from |

| When the model fails | What happens |
|---|---|
| A provider call fails | models-service sends it again within its own limits; after that the reply ends with a message and a code |
| The answer does not match a required shape | The mismatch goes back to the model once, then the turn fails |
| A guardrail check cannot run | No answer is given, and words already streamed are taken back |
| The budget is spent | One closing answer without tools, then the reply ends |

## Decisions

"Adopted" means built and in force. "Partial" means built in part. "Proposed" means planned.

### AD-1: One home for each harness job

- **Status:** adopted; partial for building the model request.
- **Binds:** every change to the kernel and to the chat path in agents-service.
- **Prevents:** two places that trim, repeat, retry or count in different ways.
- **Rule:** use the home in [Parts and where they live](#parts-and-where-they-live) (`LY7`). A second one needs a stated
  reason on this page.

### AD-2: The loop library stays behind one contract

- **Status:** adopted.
- **Binds:** `contract.py` and `strands_loop/`.
- **Prevents:** library types in stored data, ports or other services.
- **Rule:** the kernel speaks in its own events and pauses. A paused run is stored in our checkpoint, never by the library.
- **Why:** the library was replaced once already ([ADR-0014](decisions/agent-loop-library.md)).

### AD-3: The harness never knows a provider or a model

- **Status:** adopted for everything new; proposed for the rules still in the kernel.
- **Binds:** the kernel, agents-service, the workflow engine and models-service.
- **Prevents:** a change to the harness each time a model is added.
- **Rule:** a request names an alias and says what it needs, such as an answer shape or an effort level. models-service
  turns that into what the model takes. It also owns the backup model, cache marks and what a provider reports as usage.
- **Moves out of the kernel:** the answer-shape format and effort setting (`kernel.py`), the empty tool list rule
  (`driver.py`), the forced function and its backup (`structured.py`), the backup alias (`aliases.py`), and the check for
  a model name and the direct path to a provider (`models.py`).

### AD-4: The stored conversation is the record

- **Status:** adopted.
- **Binds:** chat, helper and hand-over replies.
- **Prevents:** a follow-up that forgets what was looked up, and state that lives only in one process.
- **Rule:** each request is rebuilt from the stored messages, with the tool calls and results of earlier replies. A call
  that was refused, declined or got no answer is sent with a fixed line that says how it ended. Older results are
  shortened. Past 20 messages, our own summary stands in for the oldest ones. The library's conversation
  manager stays off.
- **Rule after an approval:** a reply that goes on is sent the results and passages its agent may read at that moment, by
  the rules of a new message. One line stands in place of each of the others, so every call keeps its result. When nobody
  is in the turn, as after a decision in Reviews, a tool offered to a person counts while the agent itself still holds it
  (`holds`, beside `offers`). Passages are judged question by question, and a base that is not known counts as one the
  agent may not read (`pauses.py`, `agent_wrapper.py`).

### AD-5: One builder makes every model request, within a size limit

- **Status:** proposed.
- **Binds:** turns, closing answers, checks, summaries and memory extraction.
- **Prevents:** a request the provider refuses for its size, and a long chat that loses its first facts.
- **Rule:** one module in the kernel orders the request, counts it and trims it. It clears the oldest tool results first
  and never the new message. A cleared result leaves a line that says what was looked up. Text that changes comes last,
  so a provider can reuse the start. The summary of AD-4 moves into this module; there is never a second one.

### AD-6: Code holds rights, approvals, keys and limits

- **Status:** adopted.
- **Binds:** every tool call and every reply.
- **Prevents:** a change made without the person, or made twice (`AP4`, `AC1`).
- **Rule:** no rule of this kind lives only in instructions to the model. Facts that decide what is trusted never enter
  text the model reads.

### AD-7: Words sent mid-reply are read before the next step

- **Status:** accepted in [ADR-0019](decisions/messages-during-a-reply.md). The kernel's part is built, not in use.
- **Binds:** chat replies started by a signed-in person.
- **Prevents:** a correction that waits until the wrong work is finished.
- **Rule:** the words are stored first, then placed before the next model call. A running tool is never cut off by them.
- **Home:** the caller stores the words and gives the kernel an optional port, `JoinPort`. The hook `_Words` in the
  driver finds the place; `joining.py` asks the port and checks the words. A turn without the port sends what it sends
  without this part. No caller gives it yet.
- **Limits:** words count as read only once the model's answer is written. They are never an approval, and Stop wins over
  them. A reply that goes on after a pause takes no new words. Words taken before a pause stay in it, each
  with a note of its id (`strands_loop/state.py`), so they are not taken for the question or sent twice.
- **Why the core:** only the loop can place a message between two of its steps. The library's `BeforeModelCallEvent` is
  the public hook for it.

### AD-8: Stop ends the reply; a workflow it started goes on

- **Status:** adopted; partial, see the known gaps.
- **Binds:** `POST /v1/threads/{id}/runs/{run}/cancel` and the kernel's stop port.
- **Prevents:** more work after a person pressed Stop.
- **Rule:** the harness asks before each step's model call, before each tool call and before it pauses for an approval.
  While it waits for the model it asks about once a second (`stop_poll_seconds`), in the background, also when the
  model has sent nothing yet or falls silent: nobody waits for that read, and one that fails counts as not stopped. A
  yes that is back by the time the answer ends stops the reply, with no check of the answer after it. Every other model
  call of a reply (a check of the question or the answer, the judge of the quality bar, an answer written again, the
  closing answer at the budget) goes through one place that asks the same way, `stoppable` in `stopping.py`: none
  starts after a stop, and one under way is closed. The model's call ends with the reply, also at its time limit, so
  the model writes no further. The reply waits at most a second for the stream it closes itself. The words shown so far
  are kept, except for an agent with a guardrail: its unchecked words are taken off the screen and stay out of the
  conversation, and the reply's audit record keeps what was shown. A tool call already running ends as it would, and so
  does the judge of a check that runs inside it; a helper agent stops with the reply that asked it. A workflow run has
  its own life and its own cancel, and the chat keeps showing it ([workflows as tools](workflows-as-tools.md)).
- **Known gaps:** once the answer is written, a stopped reply still waits for the model's count of what it used. A model
  call that is complete in the very moment Stop ends it is not counted in the reply's own usage; the model service
  still charged it. A close that hangs inside the client library, when a call is cut, is not bounded. A read that never
  comes back leaves Stop unseen while that answer and any later answer of the reply is written; the checks before each
  model and tool call still see it. An approval asked for just before Stop stays open for a person to decide. The agent
  step of a workflow has no stop port, so cancelling that workflow lets the step finish first.

### AD-9: Work that outlives a reply is a workflow run

- **Status:** proposed.
- **Binds:** long tasks an agent does while the person is away.
- **Prevents:** a second queue, lease and recovery path beside the engine (`EV5`).
- **Rule:** a long task is a run of the existing [workflow engine](workflow-runner.md).
- **Not enough as built:** an agent step has the time limit of a reply, starts without the chat's history and cannot be
  stopped midway. The plan either splits a task into several steps or names what changes in the engine.

### AD-10: A reply can be followed without exposing its content

- **Status:** partial. The loop's model calls, tool calls and steps are sent to the collector that
  `OPS_TELEMETRY_ENDPOINT` names, without text. One trace that joins a whole reply is proposed.
- **Binds:** model calls, tool calls, approval waits and helpers.
- **Prevents:** a slow, costly or failing reply that no one can explain, and message text in a monitoring tool.
- **Rule:** one trace per reply, sent only to a collector the installation names, and off until it names one. It carries
  ids, sizes, times, counts and outcomes, never message or result text. The library's own trace records carry message
  text by default, so they are stripped or not exported, and a test proves it.

### AD-11: A new harness feature is an add-on first

- **Status:** adopted.
- **Binds:** every planned part below.
- **Prevents:** a kernel that grows with every idea.
- **Rule:** try a setting, a tool, a skill or a package first. A core change names what an add-on cannot do, and is
  approved on its own.

## Library or ours

The loop comes from a library. The rest is ours only where the library would bypass a gateway, a store or an approval.

| Job | In Strands 1.67.0 | We use | Why |
|---|---|---|---|
| Drive the steps | `Agent` | The library | It does the job behind our contract |
| Pause and continue | Interrupts and snapshots | The library's state, stored in our checkpoint | One store, one lease, two databases |
| Place words between steps | `BeforeModelCallEvent` | The library's hook, once AD-7 is accepted | A public hook made for this; the rules stay in the kernel |
| Keep the conversation | Session managers for files and object storage | Ours | They write outside the installation's database |
| Shorten a long chat | `SummarizingConversationManager`, `ContextOffloader` | Ours | They know nothing of our sources, masking or approvals |
| Run tools | One at a time, or together | The library, one at a time | An approval pause must hold the calls that follow it |
| Decide approvals | A classifier and trust grants | Ours, in tools-service | A model does not decide who must approve |
| Talk to providers | Provider classes and a model router | LiteLLM and provider clients, inside models-service | Keys, budgets and the call log live there |

## Planned parts

The four core changes come first, in order. The add-ons follow in any order.

| Part | What a person gets | Core or add-on | Data change | Decision |
|---|---|---|---|---|
| 1. Words mid-reply | Correct or add to a request while the agent works, or have the words sent after it | **Core**: one optional port | No migration: a new kind and statuses in `thread_inbox` | AD-7 |
| 2. Provider rules in models-service | Any connected model works the same way, with a backup when one is down | **Core** gets smaller | None | AD-3 |
| 3. One request builder with a size limit | Long chats keep their early facts and are not refused for size | **Core**: replaces several places | Optional keys on the conversation's settings | AD-5 |
| 4. Follow a reply | An admin sees where time and money went in one trace. Sending the loop's spans is built | **Core**: the shared service package and the kernel | None | AD-10 |
| Long tasks | Leave a task running and see its progress | Add-on on the workflow engine, once its plan settles AD-9 | None known yet | AD-9 |
| See more of long results | The agent reads the next part of a long result | Add-on: one tool, after part 3 | None | AD-5 |

Tool search, which offers a large set of tools a few at a time, is built. It stays a setting of the installation.

## Conventions

| Concern | Convention |
|---|---|
| Limits | Settings of the agent or the installation (`CF2`), read once per turn |
| Outside calls | Each has its own limit inside the time of the reply (`OB6`) |
| Tool results to the model | A result, or an error that says what happened and what to change (`OB3`) |
| A save that gets no answer | Reported as unsure, not failed |
| New ports | Optional, and a caller that gives none gets today's behaviour |
| Contracts | Change by addition (`AP5`) |
| Proof | A use case through the API for each part (`TS5`), on a scripted model; real models in a separate, approved run |

## Stack

Versions and licences are in [dependencies](dependencies.md). The harness uses `strands-agents`, the `openai` client and
`jsonschema`. models-service uses `litellm`.

## Operations

| Concern | Today |
|---|---|
| Recovery | A reply whose process died is taken over by a worker ([durability](durability-failure-and-audit.md)). A model call already answered is replayed from the record in models-service, not paid for again |
| Cost | Each conversation and each workflow step has a budget in models-service |
| Limits per reply | 120 seconds; 8 model steps and 6 tool calls unless the agent sets its own. Each step of a plan gets its own steps and tool calls within the same 120 seconds |
| Turning a planned part on | One setting for each part, off by default, switched on once every server runs the new release |

## Contracts

| Contract | Where |
|---|---|
| One turn: request, result, events, pause | `packages/ops_agent_kernel/src/ops_agent_kernel/types.py`, `events.py` |
| Ports the caller supplies | `packages/ops_agent_kernel/src/ops_agent_kernel/ports.py` |
| The loop contract | `packages/ops_agent_kernel/src/ops_agent_kernel/contract.py` |
| Rules for callers | `packages/ops_agent_kernel/CLAUDE.md` |
| Chat routes and stream | [API conventions](api.md), [agents-service overview](../services/agents-service/overview.md) |
| Model calls | [models-service overview](../services/models-service/overview.md) |

## What this page changes in older designs

The older pages keep their reasoning. Where they differ from this page, this page holds.

| Page | It says | Now |
|---|---|---|
| [Runtime contract and Strands loop](../design/agents-v2/runtime-contract-and-strands-loop.md) | Long conversations use the library's summarising manager | Rebuilt from the stored messages, with our own summary (AD-4) |
| Same page | The loop falls back to a second model through the library's router | models-service owns the backup model (AD-3) |
| Same page | A separate question to the tool gateway decides an approval before the call | The call itself answers that it needs a person, and nothing has run |
| [Agent spec file](../design/agents-v2/agent-spec-file.md) | An agent names a fallback model | The setting is stored and nothing reads it yet; models-service will (AD-3) |
| [Model gateway](../design/agents-v2/model-gateway.md) | The gateway must not own retries or fallback order | It retries today, and it will own the backup model (AD-3) |
| [Automatic mode and loop kinds](../design/agents-v2/automatic-mode-and-loop-kinds.md) | Long work runs from a new `background_turns` table | A run of the workflow engine (AD-9) |

## Deferred

| Decision | Waits for |
|---|---|
| A contract between agents of different companies | A customer who needs it; helpers inside one installation are built |
| Team memory and its approval | Its own design, because it changes a stored table |
| Alerts inside the product | AD-10; until then the installation's monitoring tool raises them |
| Lookups of one step run together | A measured need, and a trial that shows approval pauses still hold |
| A fixed tool list for a whole reply | A measurement that shows what a changing list costs |

## Open

| Question | What it decides |
|---|---|
| Do connected models follow words placed between tool results? | Whether AD-7 is accepted. Checked on real models before any screen is built |
| What does LiteLLM do when a backup model takes fewer settings than the first? | How AD-3 reports a setting that was left out |
