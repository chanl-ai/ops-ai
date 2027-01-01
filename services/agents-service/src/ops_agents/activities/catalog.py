"""The agent and tool catalogue the Runtime serves until the registry and the tool gateway exist.

Definitions are data loaded from the seed directory (the service's seed/ in dev, none outside it, spec 17 7), so no
demo record lives in package code (spec 17 rule 3). Each agent's version, instructions and grants come from here; the
registry replaces this loader without changing its shape.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from ops_access import tool_waits
from ops_agent_kernel.kernel import SEARCH_KNOWLEDGE
from ops_agent_kernel.types import (
    MAX_BUILTIN_CALLS,
    NEVER_HEADING,
    TOOL_SEARCH_ABOVE,
    TOOL_SEARCH_TOKENS,
    Access,
    AgentSettings,
    Guardrail,
    LoopKind,
    LoopSettings,
    PromptFragment,
    Skill,
    SkillInput,
    ToolGrant,
    WidgetTemplate,
)
from ops_contracts.chat import EffectiveSettings
from ops_contracts.skill_run import ReturnField, SkillProgram, SkillStep
from ops_service_kit.http import Json, JsonList

from ..app.skill_content import program_of
from .agent_limits import AgentLimits


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Fragment(_Model):
    text: str
    stable: bool = True


class GuardrailRule(_Model):
    """A pinned guardrail version's rule, as the agent version snapshotted it (kind blocked_topics)."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)
    guardrail_id: str = Field(alias="guardrailId")
    version: int
    name: str
    kind: str = "blocked_topics"
    topics: list[str]
    message: str
    # Topic to what it covers and what it does not; absent on versions saved before scopes existed.
    scopes: dict[str, str] = {}
    # The builder's switch on the agent version: off is never checked. Absent on pins saved before it: on.
    enabled: bool = True
    # Shown only once checked (kernel Guardrail.hold); absent on versions saved before the setting: off.
    hold: bool = Field(default=False, alias="holdUntilChecked")


class SkillInputRule(_Model):
    """One input a pinned skill version declares; its type and description are for the page, not the turn."""

    model_config = ConfigDict(extra="ignore", frozen=True)
    name: str
    required: bool = False


class SkillPinRule(_Model):
    """A pinned skill version, as the agent version snapshotted it (spec 11)."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)
    skill_id: str = Field(alias="skillId")
    version: int
    name: str
    slug: str
    use_when: str = Field(alias="useWhen")
    loading: Literal["on_match", "always"]
    instructions: str
    guardrails: list[str] = []
    tokens: int = 0
    # The skill's own reply when one of its guardrails refuses; absent on versions saved before it.
    refusal: str = ""
    # The tools the skill names, so a turn can say which app it needs and that app's state.
    tool_ids: list[str] = Field(default_factory=list[str], alias="toolIds")
    # The skill's named parts ({slug, name, useWhen, instructions, budget?}); each is offered as its own entry.
    parts: JsonList = []
    # The skill's steps and what it ends with (SkillProgram, as stored); absent on a pin saved before steps, which
    # then loads as text as it always has.
    not_when: str = Field(default="", alias="notWhen")
    steps: list[SkillStep] = []
    exit: dict[str, str] = {}
    returns: list[ReturnField] = []
    success: list[str] = []
    # What the version needs to start ({name, required}); a skill with steps does not start while one is missing.
    inputs: list[SkillInputRule] = []

    def content(self) -> Json:
        """The pin as the stored skill version it was taken from, for `kernel_skills`."""
        program = SkillProgram(
            not_when=self.not_when, steps=self.steps, exit=self.exit, returns=self.returns, success=self.success
        )
        return {
            "name": self.name,
            "useWhen": self.use_when,
            "loading": self.loading,
            "instructions": self.instructions,
            "guardrails": [*self.guardrails],
            "refusal": self.refusal,
            "parts": [*self.parts],
            "inputs": [i.model_dump() for i in self.inputs],
            **(program.model_dump(mode="json", by_alias=True, exclude_none=True) if self.steps else {}),
        }


def kernel_skills(skill_id: str, version: int, slug: str, content: Json, tokens: int = 0) -> list[Skill]:
    """A skill version as the kernel reads it: the whole skill, or one entry per part (`<skill>/<part>`) whose body is
    the shared instructions and then the part's. The one place a skill's parts become what a turn can load."""
    guardrails = tuple(str(g) for g in cast(list[Any], content.get("guardrails") or []))
    refusal = str(content.get("refusal") or "")
    loading = cast(Literal["on_match", "always"], content.get("loading") or "on_match")
    shared = str(content.get("instructions") or "")
    # A stored version's parts are objects (the skill route checks them); any other value fails below as it did.
    parts = cast(list[Json], list(cast(JsonList, content.get("parts") or [])))
    if not parts:
        # A version with steps is started and run step by step; one without has no program and loads as text.
        program = program_of(content)
        inputs = tuple(
            SkillInput(str(i["name"]), bool(i.get("required")))
            for i in cast(list[Json], list(cast(JsonList, content.get("inputs") or [])))
        )
        return [
            Skill(
                skill_id,
                version,
                str(content["name"]),
                slug,
                str(content.get("useWhen") or ""),
                loading,
                shared,
                guardrails,
                tokens or max(1, len(shared) // 4),
                refusal,
                program=program,
                inputs=inputs,
            )
        ]
    out: list[Skill] = []
    for p in parts:
        body = f"{shared}\n\n{p['instructions']}"
        out.append(
            Skill(
                skill_id,
                version,
                str(content["name"]),
                f"{slug}/{p['slug']}",
                str(p.get("useWhen") or ""),
                "on_match",
                body,
                guardrails,
                max(1, (len(body) + 3) // 4),
                refusal,
                str(p["slug"]),
                int(cast(int, p.get("budget") or 0)),
            )
        )
    return out


class WidgetPinRule(_Model):
    """A widget template version: published in the library, and snapshotted on each agent version that pins
    it, so a turn reads its tree and data schema with no lookup."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)
    widget_id: str = Field(alias="widgetId")
    version: int
    name: str
    use_when: str = Field(alias="useWhen")
    tree: Json
    data_schema: Json = Field(alias="dataSchema")
    sample: Json | None = None

    def template(self) -> WidgetTemplate:
        return WidgetTemplate(self.widget_id, self.version, self.name, self.use_when, self.tree, self.data_schema)


class SpecLoop(_Model):
    """The spec's `loop` as the version stored it (camelCase keys): the settings a turn's loop reads. The spec was
    validated when it was saved (agent_spec.Loop), so each kind's own keys are read here as optional."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)
    kind: LoopKind | None = None
    max_steps: int | None = Field(default=None, alias="maxSteps")
    max_tool_calls: int | None = Field(default=None, alias="maxToolCalls")
    parallel_reads: bool | None = Field(default=None, alias="parallelReads")
    replans: int | None = None
    show_plan: bool | None = Field(default=None, alias="showPlan")
    review_plan: bool | None = Field(default=None, alias="reviewPlan")
    max_handoffs: int | None = Field(default=None, alias="maxHandoffs")
    workflow: str | None = None
    input: dict[str, str] | None = None
    rubric: str | None = None
    judge: str | None = None
    max_rounds: int | None = Field(default=None, alias="maxRounds")


class AgentDefinition(_Model):
    id: str
    name: str
    role: str
    version: int
    instructions: list[Fragment]
    tools: list[str]
    default_kb_ids: list[str]
    # Its search_knowledge calls may search every knowledge base of its team, not only default_kb_ids (decision D19,
    # off by default; the Ops Assistant has it, as it answers from all of its team's knowledge).
    all_team_knowledge: bool = False
    # The team account each app's calls use in this agent's turns, app id to account name, pinned with the version; an
    # app with none uses the person's default, else the team's. A chat's own pick wins over it, a workflow step's too.
    accounts: dict[str, str] = Field(default_factory=dict[str, str])
    suggestions: list[str]
    # Per turn. Tool calls may be uncapped (the model-call cap still bounds the turn); model calls are always a number.
    max_tool_calls: int | None = 6
    max_model_calls: int = 8
    # Calls to present, search_tools and load_skill per turn; None takes the deployment's (OPS_MAX_BUILTIN_CALLS).
    max_builtin_calls: int | None = None
    # Granted tools offered on every turn even when the rest hide behind search (the spec's tools.pinned).
    pinned_tools: list[str] = []
    # Whether its turns may call search_knowledge (the spec's tools.knowledgeSearch); None is on when it has bases.
    knowledge_search: bool | None = None
    # Mask personal data in what the agent's turns show and return (guardrails.redactPii); on by default.
    redact_pii: bool = True
    # Per conversation: a chat thread's budget when it starts, and what each Continue adds. Always numbers; the
    # platform defaults stand in for an empty field (agent_registry.PLATFORM_CONVERSATION_*).
    max_conversation_calls: int = 200
    max_conversation_cost: float = 5.0
    # The model alias this agent runs on; None uses the runtime's alias.
    model_alias: str | None = None
    # Pinned guardrails, each its version's rule.
    guardrails: list[GuardrailRule] = []
    # Pinned skills, each its version's body and guardrails.
    skills: list[SkillPinRule] = []
    # What callers may override, from the published version; None for a fixture agent with no registry row.
    limits: AgentLimits | None = None
    # Pinned widgets, whether the model may compose layouts, and how many widgets one answer may show.
    widgets: list[WidgetPinRule] = []
    compose: bool = False
    widgets_per_turn: int | None = None
    # What it remembers about each person: on by default, with these kinds.
    memory_enabled: bool = True
    memory_kinds: tuple[str, ...] = ("fact", "preference", "episode")
    # Which skills a person may pick for one reply in a chat with this agent: any published team skill whose tools it
    # holds, only its attached skills, or none.
    skill_menu: Literal["team", "attached", "off"] = "team"
    # The brief's never rules, written last in the prompt in both prompt modes; none on a version without a brief.
    never: list[str] = []
    never_heading: str = NEVER_HEADING
    # How hard the model thinks (low, medium, high); None sends no setting. Off: one tool call at a time.
    thinking: str | None = None
    parallel_reads: bool = True
    # The version's model settings by knob name (agent_registry.model_settings_of).
    model_settings: dict[str, float | int | str] = {}
    # The spec's `loop`, and whether the spec has a workspace.
    loop: SpecLoop = SpecLoop()
    sandbox: bool = False
    # The agents a swarm turn may hand the conversation to: the spec's `agents` with `use: handoff`.
    handoffs: list[str] = []

    def granted_tools(self) -> list[str]:
        """The tool names a turn of this agent is granted: its own, plus search_knowledge when it has knowledge to
        search. The automatic knowledge block searches with the person's message, which on a follow-up ("The Okafor
        review.") misses what the agent's bases hold; the tool lets the model search with the topic's words. The
        kernel keeps each call to the turn's own bases (or the team's, for an agent given every base). A builder who
        turns knowledge search off takes the tool away, granted by name or not."""
        if self.knowledge_search is False:
            return [t for t in self.tools if t != SEARCH_KNOWLEDGE]
        tools = list(self.tools)
        if (self.default_kb_ids or self.all_team_knowledge) and SEARCH_KNOWLEDGE not in tools:
            tools.append(SEARCH_KNOWLEDGE)
        return tools

    def loop_settings(self) -> LoopSettings:
        """The turn's loop: the spec's kind and its own settings, defaults where the spec leaves one out."""
        lp, d = self.loop, LoopSettings()
        return LoopSettings(
            kind=lp.kind or d.kind,
            max_steps=lp.max_steps,
            max_tool_calls=lp.max_tool_calls,
            parallel_reads=lp.parallel_reads,
            replans=d.replans if lp.replans is None else lp.replans,
            show_plan=d.show_plan if lp.show_plan is None else lp.show_plan,
            review_plan=d.review_plan if lp.review_plan is None else lp.review_plan,
            max_handoffs=d.max_handoffs if lp.max_handoffs is None else lp.max_handoffs,
            workflow=lp.workflow,
            workflow_input=dict(lp.input or {}),
            rubric=lp.rubric,
            judge_alias=lp.judge or d.judge_alias,
            max_rounds=d.max_rounds if lp.max_rounds is None else lp.max_rounds,
            sandbox=self.sandbox,
        )


class ApprovalTemplate(_Model):
    """How a gated call is shown to the reviewer: `{field}` placeholders are filled from the call's input."""

    title: str
    action: str
    summary: str
    fields: list[tuple[str, str]]
    risk: Literal["critical", "high", "medium", "low"]
    consequence: str | None = None
    gate: str
    reviewers: str
    result: str


class ToolDefinition(_Model):
    name: str
    server: str
    description: str
    access: Access
    input_schema: Json
    kind: Literal["lookup", "draft"]
    dataset: str | None = None
    match_fields: list[str] = []
    view_title: str | None = None
    view_fields: list[tuple[str, str]] = []
    approval: ApprovalTemplate | None = None
    # Distinct people who approve a call to this write (the registry's `approvers`).
    approvers: int = 1
    # Approving asks for a step-up (the registry's `stepUp`).
    step_up: bool = False
    # The tool's "ask first" flag (tests/unit/test_write_declarations.py). True is the tool's own default answer, a
    # reviewer's approval, which beats its app and team like any tool-level setting; left out, they decide.
    requires_approval: bool | None = None

    @property
    def approval_mode(self) -> str | None:
        return "reviewer" if self.access == "write" and self.requires_approval is True else None

    def grant(self) -> ToolGrant:
        waits = tool_waits(self.access, self.approval_mode)
        return ToolGrant(self.name, self.server, self.description, self.access, self.input_schema, waits)


class PassageDefinition(_Model):
    document_id: str
    title: str
    section: str
    version: str
    text: str
    kb_id: str
    url: str | None = None


class KnowledgeBase(_Model):
    id: str
    name: str


class Catalog(_Model):
    agents: list[AgentDefinition]
    tools: list[ToolDefinition]
    datasets: dict[str, list[dict[str, str]]]
    passages: list[PassageDefinition]
    knowledge_bases: list[KnowledgeBase]
    # Published widget templates an agent version may pin, seeded from widgets.json.
    widgets: list[WidgetPinRule] = []
    # The deployment's tool search: above this many tools an agent searches for them; None, the install flag
    # tool_search is off and every tool is offered.
    tool_search_above: int | None = None
    # Its schema token budget for the same search, None with the flag off.
    tool_search_tokens: int | None = None
    # The install flag tool_rules (AgentSettings.tool_rules).
    tool_rules: bool = False
    # The deployment's per-turn cap on the kernel's own tools, for an agent that sets none.
    max_builtin_calls: int = MAX_BUILTIN_CALLS
    # Agents taken out of service (paused, unpublished): kept so a turn already under way, or an approval decided
    # after the pause, finishes on the definition it started with. No new turn starts on them.
    _retired: dict[str, AgentDefinition] = PrivateAttr(default_factory=dict[str, AgentDefinition])
    # Published versions a deployment pins, by (id, version): loaded from the registry on first use
    # (api/agent_registry.pinned_definition), so a pinned embed keeps serving its version after a newer one goes live.
    _pinned: dict[tuple[str, int], AgentDefinition] = PrivateAttr(
        default_factory=dict[tuple[str, int], AgentDefinition]
    )

    def agent(self, agent_id: str) -> AgentDefinition | None:
        return next((a for a in self.agents if a.id == agent_id), None)

    def agent_in_flight(self, agent_id: str) -> AgentDefinition | None:
        """The live definition, else the one a turn already under way started on."""
        return self.agent(agent_id) or self._retired.get(agent_id)

    def agent_at(self, agent_id: str, version: int) -> AgentDefinition | None:
        """The agent at one published version: the live one when it is that version, else a loaded pin."""
        live = self.agent(agent_id)
        if live is not None and live.version == version:
            return live
        return self._pinned.get((agent_id, version))

    def put_pinned(self, agent: AgentDefinition) -> None:
        self._pinned[(agent.id, agent.version)] = agent

    def put_agent(self, agent: AgentDefinition) -> None:
        """Makes `agent` the live definition under its id. The list is changed in place because the kernel ports, the
        graphs and the chat routes all hold this catalogue; a replacement object would leave them on the old one."""
        self.drop_agent(agent.id)
        self._retired.pop(agent.id, None)
        self.agents.append(agent)

    def drop_agent(self, agent_id: str) -> None:
        """Takes the agent out of service: chat and agent graphs refuse it until it is put back."""
        if (live := self.agent(agent_id)) is not None:
            self._retired[agent_id] = live
        self.agents[:] = [a for a in self.agents if a.id != agent_id]

    def forget_agent(self, agent_id: str) -> None:
        """Takes the agent out of service for a reply under way too, which then finds no definition to go on with."""
        self.drop_agent(agent_id)
        self._retired.pop(agent_id, None)

    def tool(self, name: str) -> ToolDefinition | None:
        return next((t for t in self.tools if t.name == name), None)

    def kb_name(self, kb_id: str) -> str:
        return next((k.name for k in self.knowledge_bases if k.id == kb_id), kb_id)

    def settings_for(
        self, agent: AgentDefinition, model_alias: str, effective: EffectiveSettings | None = None
    ) -> AgentSettings:
        """`model_alias` is the runtime's; an agent that names its own alias runs on that one. `effective` is what the
        override resolver (activities/overrides.py) allowed for this turn: its model and temperature, and instructions
        the person added, placed after the agent's so they never replace them and never break the cached prefix."""
        added = [
            PromptFragment(f"Added by the person for this conversation, after your instructions:\n{text}", False)
            for text in (effective.added_instructions if effective else [])
        ]
        return AgentSettings(
            agent_id=agent.id,
            version=agent.version,
            instructions=[*(PromptFragment(f.text, f.stable) for f in agent.instructions), *added],
            # An empty alias is unset at every layer: the agent's, then the runtime's.
            model_alias=(effective.model if effective else agent.model_alias) or agent.model_alias or model_alias,
            temperature=effective.temperature if effective else None,
            max_tool_calls=agent.max_tool_calls,
            max_steps=agent.max_model_calls,
            # Every chat answer is checked for codes, stray endings and uncited knowledge before it is kept.
            end_check=True,
            tool_search_above=self.tool_search_above,
            tool_search_tokens=self.tool_search_tokens,
            tool_rules=self.tool_rules,
            max_builtin_calls=self.max_builtin_calls if agent.max_builtin_calls is None else agent.max_builtin_calls,
            pinned_tools=frozenset(agent.pinned_tools),
            redact_pii=agent.redact_pii,
            guardrails=[
                Guardrail(
                    g.guardrail_id, g.version, g.name, tuple(g.topics), g.message, tuple(g.scopes.items()), g.hold
                )
                for g in agent.guardrails
                if g.enabled
            ],
            guardrails_off=[
                Guardrail(
                    g.guardrail_id, g.version, g.name, tuple(g.topics), g.message, tuple(g.scopes.items()), g.hold
                )
                for g in agent.guardrails
                if not g.enabled
            ],
            skills=[
                s for k in agent.skills for s in kernel_skills(k.skill_id, k.version, k.slug, k.content(), k.tokens)
            ],
            never=list(agent.never),
            never_heading=agent.never_heading,
            thinking=agent.thinking,
            parallel_reads=agent.parallel_reads,
            model_settings=dict(agent.model_settings),
            # Callers narrow widgets only: pinned ones switched off, composing off, a lower cap (resolver-checked).
            widgets=[w.template() for w in agent.widgets if not effective or w.widget_id not in effective.widgets_off],
            compose=agent.compose and not (effective and effective.compose_off),
            widgets_per_turn=effective.widgets_per_turn if effective else agent.widgets_per_turn,
        )

    def widget(self, widget_id: str, version: int | None = None) -> WidgetPinRule | None:
        """A published widget template version; the latest when `version` is None."""
        found = [w for w in self.widgets if w.widget_id == widget_id and version in (None, w.version)]
        return max(found, key=lambda w: w.version) if found else None

    def grants_for(self, agent: AgentDefinition) -> list[ToolGrant]:
        return [t.grant() for name in agent.granted_tools() if (t := self.tool(name))]


def load_catalog(
    seed_dir: Path | None,
    agents_file: Path | None = None,
    *,
    tool_search: bool = False,
    tool_search_above: int | None = None,
    tool_search_tokens: int | None = None,
    max_builtin_calls: int | None = None,
    tool_rules: bool = False,
) -> Catalog:
    """With no seed directory (outside dev, unless one is named) the catalogue is empty. `tool_search` is the install
    flag, `tool_search_above` and `tool_search_tokens` its thresholds; None takes the kernel's default, as does
    `max_builtin_calls`. `tool_rules` is the install flag of that name."""

    def read(name: str, empty: Any) -> Any:
        return json.loads((seed_dir / name).read_text()) if seed_dir else empty

    return Catalog(
        agents=json.loads(agents_file.read_text()) if agents_file else read("chat_agents.json", []),
        tools=read("tools.json", []),
        datasets=read("datasets.json", {}),
        passages=read("passages.json", []),
        knowledge_bases=read("knowledge_bases.json", []),
        # Optional: a seed directory without widget templates serves none.
        widgets=json.loads((seed_dir / "widgets.json").read_text())
        if seed_dir and (seed_dir / "widgets.json").exists()
        else [],
        tool_search_above=(TOOL_SEARCH_ABOVE if tool_search_above is None else tool_search_above)
        if tool_search
        else None,
        tool_search_tokens=(TOOL_SEARCH_TOKENS if tool_search_tokens is None else tool_search_tokens)
        if tool_search
        else None,
        max_builtin_calls=MAX_BUILTIN_CALLS if max_builtin_calls is None else max_builtin_calls,
        tool_rules=tool_rules,
    )
