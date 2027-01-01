# ops_agent_kernel: working rules

Status: current.

One agent turn on the Strands loop (docs/design/agents-v2/runtime-contract-and-strands-loop.md). The loop drives model
steps; the kernel owns everything that
crosses a boundary: context assembly, tool calls through the executor port with idempotency keys, a gated write ending
the turn as an `Interrupt` and resuming from one, guardrails, skills, tool search, chat widgets and personal-data
masking. It has no database and no Temporal. Package rules and test commands: [../CLAUDE.md](../CLAUDE.md); repo-wide
rules: [../../CLAUDE.md](../../CLAUDE.md#folder-guides).

## What it owns

| Module | What it is |
|---|---|
| `kernel` | `run_turn(req, ports)`: an async stream of `KernelEvent`s for one turn; the agent object is built per turn and holds no state |
| `turn_state` | `TurnState`: what one turn holds while it runs (calls, passages, plan, skill, limits), and the errors that end it at a limit |
| `tool_runner` | `tool`: the path of a tool call, from what may run now to what the model reads of it |
| `types` | `TurnRequest`, `TurnResult`, `AgentSettings`, `ToolGrant`, `Interrupt`, `Resume`, `ToolCallRecord`, `CitationRef`, `TokenUsage`, `Guardrail`, `Skill`, `WidgetTemplate` |
| `ports` | `ToolExecutor`, `ModelSource`, `KnowledgePort`, `ToolOutcome`: what the caller supplies; tests swap in fakes |
| `events` | The events a turn emits; the caller maps them to its stream protocol |
| `context` | `build`: the one builder of a model request, with what each part is; context in spec 15 section 3.1 order; untrusted content in labelled data blocks whose closing delimiter is escaped |
| `models`, `aliases` | `build_model(settings)` (direct provider key; an alias starting `claude-` selects Anthropic) or `ModelsServiceModels` by alias; a job's own alias (`guardrail-check`, memory extraction) falls back to the turn's model only on "no such alias" |
| `guard` | Blocked-topic guardrails: one structured classification before and after the answer; a failed check raises `GuardrailUnavailable` and the turn fails closed |
| `skills` | The skill index, always-on bodies and the `load_skill` built-in, with per-turn caps; loading a skill replaces the one carried from an earlier reply |
| `steps` | Skills that run step by step: the program a skill version stores (models in `ops_contracts.skill_run`), the problems that stop one from running, and the running-skill record's moves (start, pass, fail, exit, sub-skill, a verdict) |
| `judge` | One structured model call that says whether evidence meets a check written in words, on the `judge` alias; fails closed. Eval checks and skill step checks use it |
| `expr` | A step's rule check: a whitelist walk over `ast.parse`, reading `result` and `inputs`; nothing is compiled or executed. A rule holds only when it is known true: a comparison with a missing value has no answer, and neither has its `not` |
| `step_tools` | The built-ins `switch_skill`, `step_done` and `exit`, counted apart from the cap on kernel tools |
| `prompt_writer` | `Brief`, `Patterns`, `head(name, brief)` (the agent's stable instructions) and `tail`, written before every model request: the current step, the skill's rules, the never rules last |
| `search` | `search_tools`: finds only tools the agent is granted |
| `present`, `kinds`, `layout` | The built-in `present` tool and the widget catalogue: every tree is rebuilt from closed field lists, so no HTML, script or link leaves the kernel |
| `pii` | Masks what a turn shows and returns; re-exports `ops_pii` |

## Contract with callers

- Trust facts (tenant, team, role, approval state) never enter model-visible text; they arrive on `TurnRequest` and the
  ports (`src/ops_agent_kernel/context.py:1`).
- Every tool call goes through `ToolExecutor` with an idempotency key; tools-service implements the other side and
  returns a `ToolOutcome` (`ops_tools.tools`, `knowledge_tools`, `code_runs`).
- A provider error fails the turn with a message that says so; there is no fallback chain between providers
  (`src/ops_agent_kernel/models.py:1`).
- The model sees real values so it can chain calls on an account id; only what is shown and returned is masked.
- The running-skill record is returned on `TurnResult.run` whichever way a turn ends, and on `Interrupt.run` at a pause;
  the caller hands it back as `TurnRequest.carried_run`. A rule check runs once on the tool result as it arrives; the
  returned record is masked with the rest of the result, the one on an interrupt is not.
- One function, `steps.barred`, answers whether a granted tool may be used now. The kernel asks it when tools are
  offered, when they are searched and again when one is called (before a person is asked to approve), so a call sent
  in the model step that starts or leaves a skill is refused. Its rules, in order:
  - A tool a skill stopped in this reply keeps, or another skill holds, stays out even as the current step's tool.
  - The current step's tool may be called; a tool of another step of the running skill waits for its step.
  - A tool a skill owns (`steps.owned`) runs only as that skill's step. A skill owns every tool its steps run that
    is not a read, every tool that asks another agent (`agent__<id>`, spelled once in `ops_contracts.skill_run`), and
    every read its builder locked to the step (`SkillStep.locked`), for as long as it is attached. Any other read,
    and a write no step runs, are free.
  - While a step names a tool, that tool and knowledge search are the only systems offered.
- The record owns how a skill ended (`EndedSkill`): the exit, the step, `why` (`check`, `denied`, `error`, `held`,
  or `exit` when the model called it), the text of the check that did not pass, the author's meaning for the exit,
  and `in_reply` while the record is the one of the reply it ended in (cleared when a new reply starts, kept across
  a pause). The console draws endings from it and adds nothing.
- An ending the kernel made (every `why` but `exit`) is final for its reply: `switch_skill` and `load_skill` refuse
  that skill until the person's next message (`steps.final`). A menu pick starts it as usual.
  The record keeps the newest five endings and every ending of the current reply (`steps.trim`), so a final
  ending is never forgotten inside its reply.
- Holds (`SkillRunState.holds`, outside the capped history; the rule is written out above `_key` in `steps.py`):
  - A hold is taken the moment a step's check fails or a person denies its call, whatever retries are left and
    however the skill is then left (exit, switch, end of the reply).
  - It covers the tools of the later steps, those of skills they run included, and a denied call's own tool; never
    the tool of the step whose check failed. It is per tool, not per argument: a refund held for one charge is held
    for every charge.
  - It keeps those tools from every other skill and from a call with no skill running. A skill whose step names a
    held tool ends as failed at once, takes no hold, and the model is told which skill to start (or, when the
    kernel ended that skill in this reply, that it can start after the person's next message). The holder is
    never kept from its own holds; its own if-not jump to a later step is the author's path.
  - It ends only when the holder passes that same step, or when the agent no longer has that version of the holder
    (dropped when a turn starts; it does not come back if the skill is put back).
  - A step takes no new hold while its skill has one standing from that step or an earlier one. Accepted limit:
    when an if-not jumps forward to a step with its own check and that check fails, passing the earlier step frees
    the later step's write. Holding it as well would let two skills lock each other for good.
  - A step that runs a skill passes only when that skill ends as done, unless the step has a rule of its own,
    which then decides (`result.exit in ["done", "skip"]` lets a listed ending go on). The rule reads the results
    the skill handed back only when it ended as done; with any other exit it sees `result.exit` alone, and it must
    depend on the exit: hold for this exit and not hold for `failed`. A rule about an input or a result does not
    carry the step on after a listed exit. Only a done ending whose rule does not hold takes a hold; an exit that
    fails the step takes none. A tool error, a
    skill a step could not start, and an exit the model calls take none. An escalate, refuse or failed exit still
    keeps the skill's tools from the rest of that reply.
- A check written as a sentence (a step's check, or a branch test) is decided by the judge (`judge.verdict`, run by
  `TurnState.judge` in `turn_state.py`), never by the answering model. The kernel asks it when the step's tool result
  arrives, given only the sentence, the raw result and the skill's inputs; for a step with no tool `step_done` is a
  claim and the judge reads the reply's person message and tool results; for a step that runs a skill, the skill's
  handed-back result. `steps.to_judge` says what waits, `steps.decided` takes the verdict, and both rules and the
  judge go through `steps._verdict`: no, or no verdict, is a failed check (if-not, hold, ending). `step_done` with
  `holds` on a judged step is refused, an exit as done needs the last step's check passed, the result keeps
  `judged_by` and `reason`, and the judge's tokens join the turn's `usage`. A rule is never sent to the judge.
- A step that runs a skill hands it the inputs it declares, from the running skill's inputs and then the result of
  the step before; a required one missing fails the step.

Depends on `ops_service_kit`, `ops_contracts` and `ops_pii`. Depended on by `ops_engine`, agents-service and tools-service.

## Run and test

The kernel has no tests in this folder; they live in agents-service and run on a scripted model.

| Task | Command |
|---|---|
| The kernel's unit tests | `make test PKG=services/agents-service T="tests/unit/test_kernel.py tests/unit/test_pii_masking.py"` |
| Guardrails, skills, widgets, tool search | `make test PKG=services/agents-service T="tests/unit/test_guardrails_kernel.py tests/unit/test_skills_kernel.py tests/unit/test_widget_kinds.py tests/unit/test_tool_search_mode.py"` |
| Lint, format, types | `uv run ruff check packages/ops_agent_kernel`, `uv run ruff format --check packages/ops_agent_kernel`, `uv run pyright packages/ops_agent_kernel` |
| One real chat turn through the console's routes | `make chat AS=james SAY='…'` ([calling the API as a person](../../CLAUDE.md#calling-the-api-as-a-person)); it makes a real model call when the stack's alias is bound to one |

A change here runs agents-service's, tools-service's and `ops_engine`'s suites under `make test` with no `PKG`.

## Reference docs

- [docs/architecture/decisions/agent-loop-library.md](../../docs/architecture/decisions/agent-loop-library.md) (ADR-0014)
- [docs/architecture/agent-guardrails.md](../../docs/architecture/agent-guardrails.md)
- [docs/architecture/chat-widgets.md](../../docs/architecture/chat-widgets.md)
- [docs/architecture/runtime.md](../../docs/architecture/runtime.md)

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [layers and ownership](../../docs/architecture/standards/layers.md) (`LY1` to `LY10`), [security](../../docs/architecture/standards/security.md) (`SC1` to `SC6`), [errors, logging and observability](../../docs/architecture/standards/observability.md) (`OB1` to `OB6`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
