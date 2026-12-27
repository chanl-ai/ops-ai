# Coming from another framework

Status: current.

If you have built agents with LangChain and LangGraph, the OpenAI Agents SDK or Strands Agents, this page maps each
pattern you already use onto Ops AI. For every pattern it says what you wrote there, how you do it here, and which
example to run. Anything that is not in the current release, v1.3.0, is marked upcoming.

In those frameworks an agent is an object in your program. In Ops AI an agent is a reviewed, versioned record on the
platform, and your code creates it, publishes it and talks to it. Approvals, memory, versions and the call log come with
the platform, so you do not build them again for each agent. If you port a framework agent line by line instead, the
platform's approvals and audit trail sit unused beside an agent inside your program.

## Move one agent

<!-- site: steps -->
1. **Find your pattern** in the table below and read its short entry.
2. **Run the example it points to**, to see the Ops AI way on one small agent.
3. **Move the agent's instructions, tools and knowledge** into the file the example applies, then publish it.
4. **Check the upcoming rows** for anything your agent needs that the current release does not have yet.

Framework names on this page were read from each project's public documentation on 19 November 2026.

## All patterns

| # | Pattern | Ops AI | Example |
|---|---|---|---|
| 1 | [One agent that calls tools](#1-one-agent-that-calls-tools) | built | [Open a case](agents.md#open-a-case) |
| 2 | [Model and tool loop with limits](#2-tool-loop-with-limits) | built | [Define an agent in a file](agents.md#define-an-agent-in-a-file) |
| 3 | [Structured output](#3-structured-output) | partial | [Call an agent from a step](workflows.md#call-an-agent-from-a-step) |
| 4 | [Routing and triage](#4-routing-and-triage) | built | [Write and run a workflow](workflows.md#write-and-run-a-workflow) |
| 5 | [Handoffs](#5-handoffs) | built | [The agent file](../agents.md#the-agent-file) |
| 6 | [Agents as tools](#6-agents-as-tools) | built | [Open a case](agents.md#open-a-case) |
| 7 | [Swarm and graph of agents](#7-swarm-and-graph-of-agents) | built | [The agent file](../agents.md#the-agent-file) |
| 8 | [Plan, then carry out](#8-plan-then-carry-out) | built | |
| 9 | [Sequential and parallel workflows](#9-sequential-and-parallel-workflows) | built | [Workflow examples](workflows.md) |
| 10 | [Human approval and interrupts](#10-human-approval-and-interrupts) | built | [Hold a refund for approval](workflows.md#hold-a-refund-for-approval) |
| 11 | [Conversation memory and sessions](#11-conversation-memory-and-sessions) | built | [Chat and follow up](agents.md#chat-and-follow-up) |
| 12 | [Long-term memory](#12-long-term-memory) | built | |
| 13 | [Guardrails](#13-guardrails) | partial | |
| 14 | [Tracing](#14-tracing) | partial | [Read a run trace](workflows.md#read-a-run-trace) |
| 15 | [Evals](#15-evals) | built | [Score a change](agents.md#score-a-change) |
| 16 | [Streaming](#16-streaming) | built | [Run a reply in the background](agents.md#run-a-reply-in-the-background) |
| 17 | [MCP tools](#17-mcp-tools) | built | |
| 18 | [Runs that survive a restart](#18-runs-that-survive-a-restart) | partial | [Workflow examples](workflows.md) |
| 19 | [Scheduled agents](#19-scheduled-agents) | built | |
| 20 | [Deployment](#20-deployment) | built | |
| 21 | [Skills loaded when needed](#21-skills-loaded-when-needed) | built | [Skill examples](skills.md) |
| 22 | [Procedures that run step by step](#22-step-by-step-procedures) | built | [Step-by-step skills](step-by-step-skills.md) |

## 1. One agent that calls tools

| If you wrote | In |
|---|---|
| `create_agent(model, tools=[...])` | LangChain |
| `Agent(tools=[...])`, then `Runner.run` | OpenAI Agents SDK |
| `Agent(tools=[...])` | Strands |

The agent is a file you apply and publish. Its tools are operations your team has published, rather than functions
in your program, and you grant them to the agent by id. Run
[Define an agent in a file](agents.md#define-an-agent-in-a-file), then [Open a case](agents.md#open-a-case).

In Python you can also write a tool as a single function. Mark it with `@tool` and upload it with `ops.tools.publish(fn)`
or `opsai tools publish file.py:fn`. Ops AI reads the tool's inputs from the function's type hints. The function runs in
the platform's sandbox with only the standard library, so it has no network, file or secret access. If it imports
something the sandbox does not have, the upload is refused and the message names that import. TypeScript cannot upload
functions yet. Every other tool is a REST operation, an MCP tool or a plugin tool, as
[Build your first tool](../build-your-first-tool.md) explains.

## 2. Tool loop with limits

| If you wrote | In |
|---|---|
| `ModelCallLimitMiddleware`, `recursion_limit` | LangChain |
| `max_turns` | OpenAI Agents SDK |
| `limits={"turns": 5, ...}` | Strands |

The platform runs the loop for you, and the limits are settings on the agent, under `guardrails` in its file:
`maxToolCallsPerTurn`, `maxModelCallsPerTurn`, `maxModelCallsPerConversation` and `maxCostPerConversation`. Set them
in the file you apply in [Define an agent in a file](agents.md#define-an-agent-in-a-file).

## 3. Structured output

| If you wrote | In |
|---|---|
| `response_format=Model` | LangChain |
| `output_type=Model` | OpenAI Agents SDK |
| `structured_output_model=Model` | Strands |

Ask for a shape at the point where the answer is used. A workflow's agent step takes an `outputSchema` and
gets an object that matches it, or leaves by its error port. The classify and extract steps are bound to a schema
too. Start from [Call an agent from a step](workflows.md#call-an-agent-from-a-step).

Upcoming work adds an output shape set on the agent itself, so that chat and run calls return a typed object.

## 4. Routing and triage

| If you wrote | In |
|---|---|
| A router with `add_conditional_edges` | LangGraph |
| Structured output, then code picks the agent | OpenAI Agents SDK |
| Conditional edges in `GraphBuilder` | Strands |

In a workflow, a classify step sorts the request and a branch step sends it down a path. The
branch in [Write and run a workflow](workflows.md#write-and-run-a-workflow) does the same thing with
a number. In chat, the team's default agent is offered the specialists the person may use, and it picks one.

## 5. Handoffs

| If you wrote | In |
|---|---|
| A tool that returns `Command(goto=...)` | LangGraph |
| `handoffs=[agent]` | OpenAI Agents SDK |
| `handoff_to_agent` in a `Swarm` | Strands |

Ops AI calls this loop **Hand-overs**, and in the agent file it is `loop: {kind: swarm}`. Give an agent that loop, in the file as `loop: {kind: swarm}`, and list the agents it may hand the
conversation to. The receiving agent starts its own turn from the notes the agents have shared during this message and the hand-over
message, and answers the person directly. An agent hands over at most `maxHandoffs` times for each message (1 to 10),
never to itself, and never back to an agent that already had this message. A specialist that only answers one question
and lets the first agent carry on is the [Agents as tools](#6-agents-as-tools) pattern. See
[Choose a loop](../agents.md#choose-a-loop) and [The agent file](../agents.md#the-agent-file).

## 6. Agents as tools

| If you wrote | In |
|---|---|
| A subagent wrapped with `@tool` | LangChain |
| `agent.as_tool(...)` | OpenAI Agents SDK |
| `tools=[agent]`, `agent.as_tool()` | Strands |

Grant a published agent to another agent as `agent:<id>`. The specialist answers with its own
knowledge, tools, guardrails and approvals, for the same person. `tool_options` in
[Open a case](agents.md#open-a-case) lists the agents you may grant.

Also upcoming are specialists that take typed inputs, keep their context between calls and may ask a specialist of
their own. Today a specialist gets one question as text, and the chain is one level deep.

## 7. Swarm and graph of agents

| If you wrote | In |
|---|---|
| A `StateGraph` with agents as nodes | LangGraph |
| Peer agents that list each other in `handoffs` | OpenAI Agents SDK |
| `Swarm`, `GraphBuilder` | Strands |

A workflow takes the place of the graph. Agent steps are its nodes, with branches, joins, repeats, waits
and child workflows around them, and every step is recorded. Start from
[Call an agent from a step](workflows.md#call-an-agent-from-a-step).

A team of agents that pass work between themselves, where the model chooses the order, is the Hand-overs loop described
under [Handoffs](#5-handoffs). Each agent adds notes, and the next agent reads them. A supervisor that plans and asks its
helpers, each answering on its own thread, is the Supervisor loop.

## 8. Plan, then carry out

| If you wrote | In |
|---|---|
| `TodoListMiddleware`, or an orchestrator that starts workers with `Send` | LangChain and LangGraph |
| Agents chained in your own code | OpenAI Agents SDK |
| The `graph` tool | Strands |

Every agent has a built-in plan: a short checklist the person sees in chat, ticked off as the agent works. You do not
need to set it up. The plan belongs to one agent and does not start parallel workers. For work in parallel, use a
workflow that starts a child run for each item.

## 9. Sequential and parallel workflows

| If you wrote | In |
|---|---|
| `StateGraph` edges, fan-out and join | LangGraph |
| Plain Python and `asyncio.gather` | OpenAI Agents SDK |
| Plain Python or `GraphBuilder` | Strands |

A workflow is a typed graph in a file: triggers, data steps, branches, joins, repeats, waits, AI
steps, human review, tool calls and child workflows. Run [Workflow examples](workflows.md), and see
[Workflow example coverage](../workflow-example-coverage.md) for every step type.

## 10. Human approval and interrupts

| If you wrote | In |
|---|---|
| `interrupt()`, `HumanInTheLoopMiddleware` | LangGraph and LangChain |
| `needs_approval`, `RunState` | OpenAI Agents SDK |
| `event.interrupt(...)` in a hook | Strands |

You do not write the pause. A workflow's review step stops the run until a person decides, as you can see
by running [Hold a refund for approval](workflows.md#hold-a-refund-for-approval). In
chat, when your team's policy says that changes must wait for approval, a tool that changes something pauses the reply
until a person approves it. A team can turn on a two-person rule so that someone other than the person who asked decides. Workflows work the same way.
When an agent step needs a write approved, it waits in Human Tasks. Once a person approves, the write runs once. If they
refuse, the step stops and shows their reason.

## 11. Conversation memory and sessions

| If you wrote | In |
|---|---|
| A checkpointer and a `thread_id` | LangGraph |
| `session=SQLiteSession(...)` | OpenAI Agents SDK |
| `session_manager=...` | Strands |

Every chat is a stored thread, and you pass the thread back to continue it, as in
[Chat and follow up](agents.md#chat-and-follow-up).
You do not choose or run a store.

## 12. Long-term memory

| If you wrote | In |
|---|---|
| `store.put`, `store.search` | LangGraph |
| The `Memory()` capability of sandbox agents | OpenAI Agents SDK |
| `MemoryManager(stores=[...])` | Strands |

Memory is a setting on the agent, `memory` in its file. An agent remembers facts, preferences and past episodes for
each person. The person can list, change and erase what is remembered, and a retention setting applies.
The examples either turn memory off or leave the default. In both cases you do not write the code that saves and
recalls what the agent remembers.

## 13. Guardrails

| If you wrote | In |
|---|---|
| `PIIMiddleware`, `before_agent` hooks | LangChain |
| Input, output and tool guardrails | OpenAI Agents SDK |
| Bedrock Guardrails, hooks | Strands |

On the platform, a guardrail is a published, versioned record that agents hold. The kind built today is blocked
topics, checked on the person's message and on the answer. Personal data is masked by a setting on the agent.

More kinds of guardrail are upcoming: required citations, a rule on the answer's shape, a rule on a tool's input,
and a mode that records a hit without blocking.

## 14. Tracing

| If you wrote | In |
|---|---|
| LangSmith tracing | LangChain |
| Built-in tracing, `add_trace_processor` | OpenAI Agents SDK |
| OpenTelemetry traces and metrics | Strands |

Each workflow run keeps a record of every step, as
[Read a run trace](workflows.md#read-a-run-trace) shows. An agent lists its recent runs, as in
[Run a reply in the background](agents.md#run-a-reply-in-the-background), and every tool call and model call is logged.

The Test panel on an agent has a **Run trace** button that opens every step of one reply, in order, with how it
ended. Still upcoming are a trace of one agent reply as a nested tree, export over OpenTelemetry, and metrics.

## 15. Evals

| If you wrote | In |
|---|---|
| LangSmith datasets and evaluations | LangChain |
| Not named in its documentation | OpenAI Agents SDK |
| `strands-agents-evals` | Strands |

Give an agent a list of cases, each with checks on the reply, as in
[Score a change](agents.md#score-a-change). Four checks
are built: the reply holds a text, the agent called a tool, the agent refused, and a model judges the reply against a
rubric you write. The cases are saved on the agent and each run is kept with its pass rate and cost. `ops.agents.eval`
runs them in Python and in TypeScript, and `opsai agents eval` runs them from a terminal and exits by the publish gate,
so a CI job can stop a change that fails. A team can also require passing evals before an agent publishes.

## 16. Streaming

| If you wrote | In |
|---|---|
| `stream(stream_mode=...)` | LangGraph |
| `Runner.run_streamed` | OpenAI Agents SDK |
| `stream_async()` | Strands |

A chat reply streams its text, tool calls and citations as events, and a workflow run streams its events
too. See the modes in [Run a reply in the background](agents.md#run-a-reply-in-the-background), and `ops.chat.say` in
[Pick a skill for one reply](skills.md#pick-a-skill-for-one-reply), which returns a reply's events.

You can stop a reply while it runs with `opsai chat stop <thread> <run>` or `ops.chat.stop(thread, run)`. A stopped
reply makes no more tool calls and shows as stopped. The TypeScript SDK gets run modes in an upcoming release. Today TypeScript reads a reply's
events through `ops.chat`.

## 17. MCP tools

| If you wrote | In |
|---|---|
| `MCPAdapter` | LangChain |
| `MCPServerStreamableHttp`, `HostedMCPTool` | OpenAI Agents SDK |
| `MCPClient` | Strands |

Add an outside MCP server once, as a tool source for the team. Its tools then pass through
the same approvals, limits, masking and call log as every other tool, and you grant them to an agent like any tool:
see [Open a case](agents.md#open-a-case).

Calling a team's write tools over MCP from outside assistants in production is upcoming. Today that direction serves
read tools as test runs.

## 18. Runs that survive a restart

| If you wrote | In |
|---|---|
| A checkpoint per step, replay and fork | LangGraph |
| Temporal, Restate, DBOS or Dapr around the SDK | OpenAI Agents SDK |
| Session managers | Strands |

Workflows are durable without extra setup. Every step is recorded, a write is made once, and a run that waits for a
person holds no worker. An agent's reply is saved when it pauses for an approval, and it continues after the decision.
A reply sent through chat, in the console or with `ops.chat`, is picked up by a worker if the platform restarts
partway. A failed workflow run can be sent again from the step that failed with the console's **Retry** button or
`ops.runs.redrive` in TypeScript, and the steps that finished are not run again.

A reply started with `ops.agents.run` still runs inside the request, and a background run from Python is lost if the
calling program exits first. Replaying a workflow run, or starting again from a step you choose, is upcoming:
`opsai workflows replay` and `fork` are listed and do nothing yet.

## 19. Scheduled agents

| If you wrote | In |
|---|---|
| `client.crons.create` on Agent Server | LangChain |
| Your own scheduler calling `Runner.run` | OpenAI Agents SDK |
| A timer on your host, such as Lambda | Strands |

A workflow's schedule trigger starts it again and again: every 15 minutes, or at 07:30 on weekdays. You set it with
`ops.workflows.schedules.save` in Python or TypeScript, or with `opsai workflows schedule save`, as
[Schedule a workflow or an agent](../schedule-a-workflow.md) shows. An agent runs on a schedule through a workflow that
has the agent as a step. To run an agent once at a due time, use `ops.agents.schedule(id, message, due_at=...)` in
Python. The same key runs once.

## 20. Deployment

| If you wrote | In |
|---|---|
| LangSmith Agent Server | LangChain |
| A library inside your own service | OpenAI Agents SDK |
| AgentCore, Lambda, containers | Strands |

The platform acts as the server. One install hosts every agent, and publishing an agent makes it
reachable from chat, the API, both SDKs, the command line, a workflow step and a team mailbox. See
[Deployment options](../deployment-options.md).

Releases of the SDKs on PyPI and npm and a Helm chart are upcoming. Today you install the SDKs from the repository.

## 21. Skills loaded when needed

| If you wrote | In |
|---|---|
| A `load_skill` tool | LangChain |
| Not named in its documentation | OpenAI Agents SDK |
| SOPs turned into skill files | Strands |

A skill is a published, versioned procedure that agents hold. It loads when a request matches
its use-when line, or in every reply. Run [Skill examples](skills.md).

Both SDKs and the command line have verbs for skills: create, save a draft, publish, search what a skill may mention,
and, on the command line, apply a skill from a file and export one. See
[Manage skills](skills.md#manage-skills).

## 22. Step-by-step procedures

| If you wrote | In |
|---|---|
| A graph you draw, or one agent whose prompt and tools change per stage | LangGraph and LangChain |
| Steps written in code around the runner | OpenAI Agents SDK |
| Agent SOPs, steering | Strands |

A skill can have numbered steps. The agent sees one step at a time, a rule worked out by code can check a step's
result, and the skill ends with a named exit. An agent can also be written as a brief that keeps what it is for apart
from what it must never do. Read [Step-by-step skills](step-by-step-skills.md) and
[Write an agent brief](agents.md#write-an-agent-brief)
for the details. Use a skill with written instructions where guidance is enough, and a workflow where the order must
hold and no person is in the conversation.

## Upcoming features

Each row is something one of the three frameworks offers that Ops AI does not have in the current release, v1.3.0.

| Status | Feature | Pattern |
|---|---|---|
| Upcoming | Specialists with typed inputs, kept context and more than one level of depth | 6 |
| Upcoming | An output shape set on the agent, returned as a typed object | 3 |
| Upcoming | More guardrail kinds, and a mode that records without blocking | 13 |
| Upcoming | A trace tree for one reply, OpenTelemetry export and metrics | 14 |
| Upcoming | Agent runs started from the SDKs that survive the caller exiting, and run modes in TypeScript | 16, 18 |
| Upcoming | Replay a workflow run, or start again from one step | 18 |
| Upcoming | A tool written as one function in TypeScript | 1 |
| Upcoming | Outside assistants calling a team's write tools over MCP in production | 17 |
| Upcoming | SDKs on PyPI and npm, and a Helm chart | 20 |

## Expected result

Your agent runs on Ops AI as a published version, with the approvals, memory and call log the platform keeps, and your
program only creates it, publishes it and talks to it.

## Next

- [Agent examples](agents.md), [Skill examples](skills.md) and [Workflow examples](workflows.md): run the code.
- [What's built today](../whats-built-today.md): Every capability as built, partial or planned.
