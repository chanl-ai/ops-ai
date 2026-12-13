# Chat builder

Status: current. The service routes, both SDKs and the CLI are built (release 1.4.0); the chat builder screen is not,
and the console's Draft dialog on the brief card is the one screen that drafts today.

A builder describes a job in their own words and the system drafts the whole agent: instructions, the tools and
knowledge that fit, guardrails and test cases. Each part appears as a section the builder accepts, skips or asks to
change by replying. Nothing is saved until they accept, and what is saved is an ordinary draft that still has to pass
its tests and a reviewer before it goes live. This page fixes how the draft is produced, what the builder approves, and
what the drafter is never allowed to do.

## Purpose

| Goal | Measure |
|---|---|
| A non-engineer gets a working draft from a description | From a 2-sentence description, the draft passes spec validation with no edits in at least 9 of 10 seeded descriptions |
| Suggestions are real | Every suggested tool, knowledge base and guardrail is one the builder may use, found by search, never invented |
| The person stays in charge | No section reaches the saved spec without an accept; the save is the normal whole-spec save |

## What it owns and what it must not own

| Owns | Must not own |
|---|---|
| Turning a description and follow-up messages into a draft spec with a reason per section | Saving. The console saves the accepted spec through the spec route |
| Searching the catalogues the builder may use | Granting anything. A suggested tool the builder cannot use is never shown |
| Drafting eval cases, including cases that check the mode | Publishing, the evals gate, the reviewer |

It replaces `POST /v1/agents/{id}/brief-draft`, which is removed. The Draft button on an agent's brief card calls
`spec/draft` with the agent's spec as `draft` and every part but the prompt in `accepted`, so only the brief comes back
changed (`apps/console/src/lib/api/http.ts`, `briefDraftOf` in `apps/console/src/lib/agent-spec-fields.ts`).

## How a draft is made

The drafter is a fixed internal agent that runs on the same runtime as every other agent, with read-only tools and no
workspace. It is not a published agent and has no spec a tenant can edit.

| Step | What happens | Tool the drafter uses |
|---|---|---|
| 1 | Reads the description and any earlier draft | none |
| 2 | Searches tools the builder may use | `find_tools(query)` |
| 3 | Searches knowledge bases, skills and guardrail records | `find_knowledge`, `find_skills`, `find_guardrails` |
| 4 | Searches published agents for helpers | `find_agents` |
| 5 | Returns the draft as a typed answer | The kernel's `final_result` tool with the `{reply, spec, why}` schema |

The find tools are in-process (named apart from the kernel's own `search_tools`, which would replace a grant of that name) (`DrafterTools` in `services/agents-service/src/ops_agents/app/spec_drafts.py`). They
search what the person may use, read once per draft: tools, knowledge bases, skills and guardrails only where the
person holds that area's View cell, and helpers only agents the person may chat with (`chat: run` in the helper's
team, the check a hand-over makes). The drafter has no write tool, so a draft can change nothing.

The routes apply the same cells, so the offers filter is not the only guard. Create from a spec, spec save, try and
validate refuse each tool, knowledge base, skill, guardrail, helper, hook or sandbox host the spec adds, and a budget
ceiling it raises, that the caller could not have set: 403 `grant_refused` with one problem per item and its path (validate lists them with its other problems).
What the newest version already holds stays, so a person who may edit but not grant still saves other parts
(`grant_problems` in `services/agents-service/src/ops_agents/api/routers/agent_spec.py`; exceptions register E61).
Both read one table, `GRANTS`: a kind's view cell for tools, knowledge, skills and guardrails, `chat.run` for a helper,
`secrets_egress.manage` for a hook (a Security admin), `tools.create` for a sandbox host, and `agents.publish` to raise
the budget ceiling. The drafter still never drafts hooks, hosts or a budget.

Rules the server applies to the drafter's answer before returning it:

| Rule | What happens when broken |
|---|---|
| Every id in the draft is one the person's searches could return | The id is removed and the section gets a note: "Left out, not a tool you may use: …". The check is against everything the person may use, not only what this turn searched |
| The draft validates against the spec rules ([agent spec file](agent-spec-file.md)) | Problems are attached to their sections; the section is shown with the problem and cannot be accepted until changed |
| `limits.budget` is never drafted | Removed with the note "The budget is set by the platform default, not by a draft". No team cap record exists yet, so the platform default applies |
| `hooks` and `sandbox.network`, `sandbox.secrets` are never drafted | Those are removed with the note "Set by a security admin" or "Add hosts and secrets on the Sandbox tab" |
| A part in `accepted` comes back as given; a part in `skipped` stays empty | The drafter's answer for those parts is ignored, in this draft and every later one that names them |
| `loop` is left out unless the description asks for a fixed way of working | The draft is automatic by default |
| At least four eval cases: one lookup that must stay `direct`, one change that must pause for approval when the draft has a write tool, one refusal when it has a guardrail, one typical request | Missing kinds are listed in the Tests section as "Not drafted: …" |

## Interfaces

`POST /v1/agents/spec/draft`. It saves nothing and is safe to repeat.

```python
class SpecDraftIn(In):  # extra="forbid"
    description: str = Field(min_length=1, max_length=8000)
    draft: AgentSpec | None = None  # the current draft, when revising
    accepted: list[SectionName] = []  # sections the person already accepted: returned from `draft` unchanged
    skipped: list[SectionName] = []  # sections the person skipped: returned empty, never proposed again
    message: str | None = Field(default=None, max_length=4000)  # the follow-up, when revising
    agent_id: str | None = None  # set when drafting changes to an existing agent


SectionName = Literal[
    "basics",
    "instructions",
    "tools",
    "knowledge",
    "skills",
    "helpers",
    "guardrails",
    "output",
    "limits",
    "tests",
    "loop",
    "sandbox",
    "hooks",
]


class DraftSection(Out):
    name: SectionName
    title: str  # "Tools"
    status: Literal["proposed", "unchanged", "empty", "needs_change"]
    why: str  # one or two sentences shown under the section
    patch: dict[str, JsonValue]  # the spec fields this section would set, for example {"toolIds": [...]}
    items: list[DraftItem]  # what the card lists: {id, name, description, kind, access?}
    problems: list[SpecProblem]


class SpecDraft(Out):
    spec: AgentSpec  # accepted sections plus every proposed one
    sections: list[DraftSection]  # always all 13, in the order above
    reply: str  # what the builder reads in the chat, at most 600 characters
    usage: DraftUsage  # model calls and cost of this draft
```

The response is an ordinary envelope. A streamed variant is not built in 1.4.0: a draft is one request of a few seconds
and the console shows a drafting state.

`POST /v1/agents/spec/try` runs one test turn on an unsaved spec, so a builder can try the draft before accepting it:

```python
class SpecTryIn(In):
    spec: AgentSpec
    say: str = Field(min_length=1, max_length=8000)


class SpecTryOut(Out):
    events: list[dict[str, JsonValue]]  # tool calls, would_pause, handoff, then the reply
    reply: str
    modes: list[str]
    would_pause: dict | None  # where a live turn would wait for a person: gate, reviewers, tool
    handoff: dict | None  # {to, toName, message}: the target runs no turn
```

A try keeps no thread: it is one turn of the Test panel's harness (`defined_turn` in
`services/agents-service/src/ops_agents/api/agent_test.py`). A write is never sent: the try's tool port refuses every
write tool, so the turn pauses where a live one would wait for approval. A hand-over is reported with its target and
message; only agents the person may chat with are offered as targets. Each try spends from its own `draft` budget.

### Errors

| Status | `code` | When |
|---|---|---|
| 400 | `validation_failed` | The body is malformed |
| 422 | `spec_invalid` | `spec/try` of a spec the save would refuse, with a JSON pointer per problem |
| 403 | `forbidden` | The caller may not create agents in the team, or edit the agent named by `agentId` |
| 429 | `drafts_limit` | More than `OPS_AGENTS_DRAFTS_PER_HOUR` drafts by one person this UTC hour; `details.retryAt` is when drafting returns |
| 503 | `model_unavailable` | No model gateway, or the drafter's model call failed; the earlier draft is unchanged |

A draft that stops at its step or cost limit is not an error: it answers 200 with what was drafted, `usage.partial`
true, and a reply that starts "This draft is partial".

## Data model

No table. A draft lives in the browser until it is saved as a spec. Each draft request creates a budget of kind
`draft` at the model gateway, capped at `OPS_AGENTS_BUILDER_BUDGET_USD`, and its calls name it, so the gateway refuses
the drafter's calls past it. The budget ids are `draft:<person hash>:<UTC hour>:<n>`, so the hourly limit is the
number of those budgets that exist (`POST /v1/models/budgets/query`), with no counter in the agents service. A try's
budget is `draft-try:<person hash>:<id>` and is not counted.

| Item | Where | Retention |
|---|---|---|
| Draft in progress | The console's page state; lost on reload, by design, with a "Leave without saving?" prompt | none |
| Usage | The `draft` budgets and the model gateway call log | As the call log |

## Flows

```mermaid
sequenceDiagram
    autonumber
    participant B as Builder
    participant C as Console
    participant A as Agents service
    participant K as Drafter (kernel turn)
    participant T as Tool gateway
    B->>C: "Answer loan servicing questions and prepare payoff quotes"
    C->>A: POST /v1/agents/spec/draft {description}
    A->>K: run_turn (read-only search tools, typed answer)
    K->>T: find_tools("loan payoff") as the builder
    T-->>K: 3 tools the builder may use
    K-->>A: SpecDraft answer
    A->>A: drop ids no search returned, validate, set server-owned fields
    A-->>C: sections[13], spec, reply
    B->>C: accept Instructions and Tools, skip Helpers, reply "add a refusal for investment advice"
    C->>A: POST draft {draft, accepted, message}
    A-->>C: revised sections, accepted ones unchanged
    B->>C: Create agent
    C->>A: POST /v1/agents {spec}
```

Failure paths:

```mermaid
sequenceDiagram
    autonumber
    participant C as Console
    participant A as Agents service
    participant K as Drafter
    C->>A: POST draft
    A->>K: run_turn
    K-->>A: answer names tool "core_banking.close_loan" that no search returned
    A->>A: remove it, note on the Tools section
    A-->>C: Tools section status needs_change, why "No matching tool was found for closing a loan"
    C->>A: POST draft (tool search finds nothing at all)
    A-->>C: Tools section status empty, items []
    Note over C: the console shows the "No tool fits" state with a link to the tool catalogue
    C->>A: POST draft while the model gateway is down
    A-->>C: 503 model_unavailable
    Note over C: the earlier draft stays on screen with "Couldn't draft. Try again."
```

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `OPS_AGENTS_BUILDER_ALIAS` | `builder` | The model alias the drafter runs on. An install without that alias answers 503 `model_unavailable`; there is no fallback |
| `OPS_AGENTS_DRAFTS_PER_HOUR` | `30` | Drafts one person may ask for in an hour |
| `OPS_AGENTS_BUILDER_BUDGET_USD` | `0.25` | Budget of one draft request |
| `OPS_AGENTS_BUILDER_MAX_STEPS` | `8` | Step limit of the drafter's turn |

The builder alias needs gpt-5.4-mini or stronger: a nano model answers a partial draft (Basics only) that stops on `schema_error` (seen on gpt-5-nano, which OpenAI has since retired). The seeded `builder` alias names model `builder`, which a real provider refuses, so point it at a real model before drafting on a live stack: `ALIAS=builder MODEL=gpt-5.4-mini make demo-model`. A draft on gpt-5-mini took about 50 s, 6 to 7 model calls and about $0.02; it is not measured on gpt-5.4-mini.

When a draft breaks a spec rule in a part the person has not accepted, the route asks the drafter once to fix the listed problems and keep the rest. If that second answer fails or stops short, the first draft is returned with its problems marked. The console waits up to three minutes for a draft (`MODEL_TURN_MS` in the TypeScript SDK) and its Stop cancels the request; the server still counts a stopped draft toward the hour.

## Security, cost and limits

| Concern | Rule |
|---|---|
| The description is untrusted text | It is placed in a labelled data block like any other untrusted content (`packages/ops_agent_kernel/src/ops_agent_kernel/context.py:1`). The drafter has only read-only search tools, so an instruction hidden in a description can at most change the text of the draft, which a person reviews section by section |
| A drafted agent with too much power | The server, not the model, sets the budget ceiling; hooks, hosts and secrets are never drafted; every id must come from a search made as the builder |
| Cost | One draft is bounded by its own budget and step limit; the per-person rate limit bounds the total |
| Review | Unchanged: the evals gate and a reviewer's approval of the publish request |
| Personal data | A description is sent to the model like a chat message and is not stored by the agents service |

## Acceptance criteria

| # | Failure mode | Test proves |
|---|---|---|
| 1 | The draft names a tool the builder cannot use | A scripted drafter answer with an id no search returned: the response's spec lacks it and the Tools section carries the note |
| 2 | An accepted section changes on a revise | A revise with `accepted: ["instructions"]` returns that section `unchanged` with an identical patch, even when the scripted drafter rewrote it |
| 3 | The drafter sets its own budget | A scripted answer with `ceilingUsd: 900` returns no budget and a note |
| 4 | Hooks or sandbox hosts are drafted | A scripted answer with `hooks` and `sandbox.network.allow` returns neither, each with a note |
| 5 | A draft is saved without an accept | The draft route writes no agent, version or eval-case row |
| 6 | A viewer drafts agents | 403 for a caller who may not create agents |
| 7 | A try run reaches a live system | A `spec/try` turn that calls a write tool reports `wouldPause` and writes no row |
| 9 | The hourly limit counts a team, not a person | The third draft of a person past a limit of two is 429; another person still drafts |
| 10 | A try hides a hand-over or runs its target | The try reports `handoff` with the target and message, and an eval's `hands_to` passes on it |
| 8 | The drafted tests do not check the mode | A draft with a write tool and a guardrail contains the four kinds of case, or lists the missing kind |

## Use cases per layer

| Use case | api | sdk | cli | ui |
|---|---|---|---|---|
| Draft an agent from a description, accept some sections, create it (uc-962) | `POST /v1/agents/spec/draft`, `POST /v1/agents {spec}` | `ops.agents.draft`, `ops.agents.apply_spec` | `opsai agents draft "<job>" -o file.yaml`, `opsai agents apply` | Not built: the chat builder screen |
| Try a draft before saving (uc-962) | `POST /v1/agents/spec/try` | `ops.agents.try_spec` | `opsai agents try -f FILE --say "MESSAGE"` | Not built |
| Draft an agent's brief (uc-018) | `POST /v1/agents/spec/draft` with every other part accepted | | | The Draft dialog on the brief card |

## Files to add, change and delete

| Package | Add | Change | Delete |
|---|---|---|---|
| `services/agents-service` | `app/spec_drafts.py` (the search tools, the drafter's message and the server rules) | `api/routers/agent_spec.py` gains `draft` and `try`; `api/agent_test.py` gains `defined_turn` | `app/brief_draft.py` and `POST /v1/agents/{id}/brief-draft` |
| `services/models-service` | Seed: alias `builder` | | |
| `apps/console` | | `components/agents/draft-brief-dialog.tsx` calls `spec/draft` | |

## Open points

| # | Open point | Settled by |
|---|---|---|
| 1 | Which model alias drafts well enough to meet the 9-of-10 measure, and at what cost per draft | Experiment 3, part f: the ten seeded descriptions on two aliases, counted by validation passes and by accepted sections |
| 2 | Whether the builder should also draft hook policies for a security admin to review | Later release; a hook policy is a security record and has its own review |
| 3 | Whether a draft in progress should survive a reload | After the first builders use it; a server-side draft would need a table and a retention rule |
