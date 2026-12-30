"""The workflow runner's AgentPort in agents-service: an agent step runs one kernel turn of the agent's published
version, on the same kernel ports a chat turn uses (its model through models-service when configured, its granted
tools through the tool gateway, its knowledge bases through kb-service).

The turn's id is the step's (run:node:iteration), so its tool keys repeat on a re-run and the gateway answers a write
once; inside the worker the LangGraph config names the run as the thread, so the model-call ledger replays a
recorded response on a re-run instead of calling the model again.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol, cast

from ops_access import BY_KEY, who_can
from ops_agent_kernel import plan as planner
from ops_agent_kernel.events import TurnFinished
from ops_agent_kernel.kernel import KERNEL_TOOLS, run_turn
from ops_agent_kernel.models import ModelsServiceModels, NoModelKeyError, build_model
from ops_agent_kernel.ports import KernelPorts
from ops_agent_kernel.types import (
    AgentSettings,
    ApprovedCall,
    LoopSettings,
    PromptFragment,
    RanCall,
    TurnRequest,
    TurnResult,
)
from ops_agents.activities.catalog import AgentDefinition, Catalog, load_catalog
from ops_agents.activities.gateway import GatewayClient, GatewayToolExecutor, current_run_context, using_accounts
from ops_agents.activities.knowledge import KbService, Knowledge, NoKnowledgeService
from ops_agents.activities.overrides import Overrides, limits_for
from ops_agents.activities.overrides import resolve as resolve_settings
from ops_agents.activities.tool_directory import CatalogTools, ToolDirectory, ToolsOperations, grants_for
from ops_agents.activities.tools import LocalToolExecutor
from ops_agents.domain.accounts import chosen_accounts
from ops_engine.ports import AgentRequest, AgentResult, PromptRequest, outside_call
from ops_identity import ServiceClient
from ops_metering import Budget
from ops_service_kit.errors import NotFound, Unprocessable
from ops_service_kit.http import Json
from ops_service_kit.ids import input_hash
from ops_service_kit.model_calls import CUT_OFF, EMPTY, FILTERED
from ops_service_kit.settings import Settings
from ops_store import isolation

from ..graphs.common import today
from ..graphs.metering import step_calls
from ..store.agent_registry import AgentRegistry
from ..store.engine import AsyncEngine
from .agent_registry import definition_of
from .budgets import BudgetedSource, GatewayBudgets, budgeted, gateway_budgets, spending_from, step_budget
from .error_words import WordedTools


class AgentUnavailableError(RuntimeError):
    """The step's agent is unknown, unpublished or paused, or the turn could not reach a model. `code` is the model
    gateway's own reason, or `model_unavailable` when it was away; None when the agent itself cannot run."""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


# What a proxy or a gateway that is starting answers in the model gateway's place, with no code of its own.
AWAY = frozenset({502, 503, 504})


def unanswered(result: TurnResult, what: str) -> AgentUnavailableError:
    """The failure of a turn or call (`what`) the model gave no answer to, with the reason a later try decides by."""
    away = result.unreached or result.error_status in AWAY
    code = result.error_code or ("model_unavailable" if away else None)
    return AgentUnavailableError(result.error or f"the {what} stopped: {result.stop_reason}", code)


# Who may turn AI steps on is the policy's own grid cell, so the sentence follows the roles grid.
_AI_STEPS_BY = who_can(*BY_KEY["aiSteps"].changed_by)
AI_STEPS_OFF = (
    f"AI steps are off for this team. {_AI_STEPS_BY[0].upper()}{_AI_STEPS_BY[1:]} can turn them on in Settings, "
    "Policies."
)


# The kernel codes for a reply the model ended without a whole answer.
REPLY_ENDED = (CUT_OFF, FILTERED, EMPTY)


@dataclass(frozen=True)
class StepRules:
    """What a team's settings say about its AI steps, read live: whether they may run (aiSteps) and whether
    people reading its runs see personal data masked (aiStepsMaskPersonalData)."""

    allowed: bool
    masks: bool


class RunRules(Protocol):
    async def rules(self, run_id: str | None) -> StepRules:
        """The rules for the team the run is in."""
        ...


@dataclass
class KernelPrompts:
    """The engine's PromptPort and the AI step route's: one kernel call per step under its team's rules. A team
    with AI steps off is refused here at run, not only when a workflow is saved, so turning the setting off stops
    the steps already saved."""

    ports: KernelPorts
    model_alias: str
    rules: RunRules | None = None

    async def prompt(self, request: PromptRequest) -> AgentResult:
        """No saved agent, so no tools, no knowledge and no agent limits; the step's model alias, else the workspace's.
        Without a rules source every step runs, masked."""
        rules = await self.rules.rules(request.run_id) if self.rules is not None else StepRules(True, True)
        if not rules.allowed:
            return AgentResult(False, error=AI_STEPS_OFF, code="ai_steps_off")
        alias = request.model_alias or self.model_alias
        with outside_call(), step_calls(request.turn_id):
            result = await kernel_call(
                self.ports,
                key=request.turn_id,
                instructions=request.instructions,
                message=request.message,
                schema=request.output_schema,
                model_alias=alias,
                agent_id="workflow_step",
                # Real in the step's output, for the steps after it; masked where people read the run.
                redact_pii=False,
            )
        # The alias asked for and the one that answered (another only when the alias fell back); models-service names
        # its aliases, never the provider's model id, so that is the most the step can record.
        model: Json = {"alias": alias, "model": result.model_name or alias}
        if result.status == "completed":
            return AgentResult(True, result.output, result.text, model=model)
        if result.stop_reason in ("schema_error", "no_output") or result.error_code in REPLY_ENDED:
            # As an agent step's: a retry repeats the same call and its spend, so the error port takes it at once. A
            # reply cut off, filtered or declined is the model's answer, not an outage.
            code = result.error_code if result.error_code in REPLY_ENDED else result.stop_reason
            return AgentResult(False, text=result.text, error=result.error, code=code, model=model)
        raise unanswered(result, "model call")


async def kernel_call(
    ports: KernelPorts,
    *,
    key: str,
    instructions: str,
    message: str,
    schema: Json,
    model_alias: str,
    agent_id: str,
    redact_pii: bool = False,
) -> TurnResult:
    """One kernel turn with no tools and no knowledge whose answer must match `schema`, on `model_alias`: memory
    extraction's call and every AI step's. The ledger records it under `key`; each caller reads the result its
    own way."""
    req = TurnRequest(
        turn_id=key,
        run_id=key,
        settings=AgentSettings(
            agent_id=agent_id,
            version=1,
            instructions=[PromptFragment(instructions, True)],
            model_alias=model_alias,
            max_tool_calls=0,
            max_steps=2,
            redact_pii=redact_pii,
        ),
        tools=[],
        transcript=[],
        user_turn=message,
        kb_ids=[],
        output_schema=schema,
    )
    result: TurnResult | None = None
    async for event in run_turn(req, ports):
        if isinstance(event, TurnFinished):
            result = event.result
    assert result is not None, "run_turn always ends with TurnFinished"
    return result


# A pause a step's review cannot answer: a helper agent's own held write, decided only in its own thread.
PAUSED_IN_STEP = (
    "The agent stopped for a person's approval in another conversation, and a workflow step cannot give it. Turn the "
    "approval off for that agent's tools, or run it from a chat."
)


def _paused(result: TurnResult) -> AgentResult:
    """A turn stopped for a person, who decides in Human Tasks: a plan review with the plan the agent proposed (the
    step resumes with it kept), or a write with the call as the gateway keys it (the step runs the turn again with the
    approval, so the write is sent once). A helper's nested pause takes the step's error port, without a retry."""
    assert result.interrupt is not None
    call = result.interrupt.pending_call
    if call.tool == planner.NAME:
        plan, _ = planner.given(call.input)
        if plan is not None:
            return AgentResult(
                False,
                text=result.text,
                error=result.interrupt.needed,
                code="plan_review",
                plan=cast(Json, dict(plan)),
                ran=_ran(result),
            )
    if result.interrupt.nested is not None:
        return AgentResult(False, text=result.text, error=PAUSED_IN_STEP, code="paused")
    held: Json = {"tool": call.tool, "input": call.input, "step": call.key}
    return AgentResult(
        False, text=result.text, error=result.interrupt.needed, code="write_review", call=held, ran=_ran(result)
    )


def _ran(result: TurnResult) -> tuple[Json, ...]:
    """The writes the turn sent before it paused, so the rerun after the decision answers them instead of sending
    them again; reads and the kernel's own tools reach no system that keeps an effect."""
    return tuple(
        {"key": r.key, "tool": r.tool, "inputHash": r.input_hash, "output": r.output}
        | ({"notEnded": r.not_ended} if r.not_ended else {})
        for r in result.tool_calls
        if r.status == "ok" and r.access != "read" and not r.cached and r.tool not in KERNEL_TOOLS
    )


class CallMinter(Protocol):
    """Mints the token of a write a run's review approved, at the call (engine_host.ApprovalMinter)."""

    async def mint(self, run_id: str, call: Json, approval: Json) -> str | None: ...


@dataclass
class KernelAgents:
    db: AsyncEngine
    catalog: Catalog
    ports: KernelPorts
    directory: ToolDirectory
    model_alias: str
    # The rules each AI step's run follows (aiSteps, aiStepsMaskPersonalData); without them every step runs, masked.
    rules: RunRules | None = None
    # The gateway's budgets: each agent step spends from its own (step:<run>:<node>), set from the agent's
    # per-conversation caps before the turn. None without models-service, when no budget holds.
    budgets: GatewayBudgets | None = None
    # The agents_v2 flag: on, a step runs its agent's own loop (a plan review pauses the step in Human Tasks); off, the
    # default loop, so an existing workflow behaves after an upgrade as it did before.
    agent_loop: bool = False
    # Tokens for writes a step's review approved; None without a gateway, when an approved write is held again.
    minter: CallMinter | None = None

    async def _approved(self, request: AgentRequest) -> list[ApprovedCall]:
        """The approved writes the turn may send, each with its token; one whose approval no longer holds is left out,
        so it is held again."""
        out: list[ApprovedCall] = []
        run_id = request.turn_id.split(":", 1)[0]
        for given in request.approved_calls:
            call, approval = cast(Json, given.get("call") or {}), cast(Json, given.get("approval") or {})
            token = await self.minter.mint(run_id, call, approval) if self.minter is not None and call else None
            if token is not None:
                out.append(ApprovedCall(str(call["step"]), input_hash(call["input"]), token))
        return out

    async def _step_budget(self, agent: AgentDefinition, turn_id: str) -> str | None:
        if self.budgets is None or turn_id.count(":") < 2:
            return None
        run, node, _ = turn_id.rsplit(":", 2)
        budget_id = step_budget(run, node)
        team = isolation.team()
        if team is None:
            return None
        caps = Budget(agent.max_conversation_calls, None, Decimal(str(agent.max_conversation_cost)))
        await self.budgets.put(budget_id, "step", team, caps)
        return budget_id

    async def turn(self, request: AgentRequest) -> AgentResult:
        reg = AgentRegistry(self.db)
        try:
            row = await reg.row(request.agent_id)
        except NotFound as e:
            raise AgentUnavailableError(f"agent {request.agent_id} does not exist") from e
        if row.published_version is None or row.paused:
            raise AgentUnavailableError(f"agent {request.agent_id} is not published and live")
        version = int(row.published_version)
        agent = definition_of(request.agent_id, version, (await reg.version(request.agent_id, version)).spec)
        try:
            settings = self._step_settings(agent, request)
        except Unprocessable as e:
            # A model the agent does not allow is the step's setting, not a passing fault: the error port, no retry.
            return AgentResult(False, error=str(e), code="step_setting")
        # The compiler appends "\n\nInput:\n" and the mapped JSON; search the prompt so those names and ids do not
        # drown the handbook terms.
        prompt, sep, _ = request.message.partition("\n\nInput:\n")
        req = TurnRequest(
            turn_id=request.turn_id,
            run_id=request.turn_id,
            settings=settings,
            tools=await grants_for(self.directory, agent.granted_tools()),
            transcript=[],
            user_turn=request.message,
            search_text=prompt if sep else request.message,
            kb_ids=agent.default_kb_ids,
            all_team_knowledge=agent.all_team_knowledge,
            output_schema=request.output_schema,
            # The agent's own loop, so a step reviews plans (and keeps the loop's limits) as the agent does in chat.
            loop=agent.loop_settings() if self.agent_loop else LoopSettings(),
            carried_plan=request.carried_plan,
            approved_calls=await self._approved(request),
            ran_calls=[
                RanCall(
                    str(r["key"]),
                    str(r["tool"]),
                    str(r["inputHash"]),
                    r.get("output"),
                    str(r["notEnded"]) if r.get("notEnded") else None,
                )
                for r in request.ran_calls
            ],
            today=today(at=datetime.fromisoformat(request.started_at) if request.started_at else None),
        )
        result: TurnResult | None = None
        # The agent's own account per app, under the choice of the chat or agent that started the run.
        with (
            using_accounts(chosen_accounts(agent=agent.accounts, chat=current_run_context().accounts)),
            outside_call(),
            step_calls(request.turn_id),
            spending_from(await self._step_budget(agent, request.turn_id)),
        ):
            async for event in run_turn(req, self.ports):
                if isinstance(event, TurnFinished):
                    result = event.result
        assert result is not None, "run_turn always ends with TurnFinished"
        model: Json = {"alias": settings.model_alias, "model": result.model_name or settings.model_alias}
        if result.status == "completed":
            return AgentResult(True, result.output, result.text, model=model)
        if result.stop_reason in ("schema_error", "no_output") or result.error_code in REPLY_ENDED:
            # The answer is wrong, or the turn ended without one (a tool limit, a refusal, no knowledge, a reply cut
            # off, filtered or declined): a retry repeats the same turn and its spend, so the step's error port takes
            # it at once, with the reason.
            code = result.error_code if result.error_code in REPLY_ENDED else result.stop_reason
            return AgentResult(False, text=result.text, error=result.error, code=code, model=model)
        if result.status == "interrupted" and result.interrupt is not None:
            return _paused(result)
        # Anything else (no model, a refused call) is a failed attempt: the wrapper tries an outage again, and
        # takes the error port with anything else.
        raise unanswered(result, "turn")

    async def prompt(self, request: PromptRequest) -> AgentResult:
        """An AI step's call, through the one prompt port the AI step route also uses."""
        return await KernelPrompts(self.ports, self.model_alias, self.rules).prompt(request)

    def _step_settings(self, agent: AgentDefinition, request: AgentRequest) -> AgentSettings:
        """The agent's settings with the step's own: its model through the override resolver, so the agent's limits
        still decide which models are allowed, and its tool-call cap, which can only lower the agent's."""
        effective = None
        if request.model_alias:
            limits = limits_for(agent, self.model_alias)
            effective = resolve_settings(limits, agent.default_kb_ids, turn=Overrides(model=request.model_alias))
        settings = self.catalog.settings_for(agent, self.model_alias, effective)
        if request.max_tool_calls is not None:
            caps = [c for c in (settings.max_tool_calls, request.max_tool_calls) if c is not None]
            settings = replace(settings, max_tool_calls=min(caps))
        # Workflow data stays real so a later step (a Send) gets the real address; people's reads of the run mask it.
        # The agent's redactPii still masks its chats.
        return replace(settings, redact_pii=False)


@dataclass
class KernelModels:
    """One structured model call (memory extraction): one kernel turn with no tools and no knowledge, on the
    deployment's alias, whose answer must match the JSON Schema. The kernel's ledger records the call under `key`."""

    ports: KernelPorts
    model_alias: str

    async def structured(self, system: str, user: str, schema: Json, *, key: str) -> Any:
        with outside_call():
            result = await kernel_call(
                self.ports,
                key=key,
                instructions=system,
                message=user,
                schema=schema,
                model_alias=self.model_alias,
                agent_id="extract",
            )
        if result.status == "completed":
            return result.output
        if result.stop_reason == "schema_error" or result.error_code == EMPTY:
            # The step checks the answer itself and asks again once; an answer it cannot read, or none, counts as
            # empty.
            return result.output if result.output is not None else {}
        raise unanswered(result, "model call")


def kernel_agents(
    settings: Settings,
    db: AsyncEngine,
    *,
    gateway: GatewayClient | None,
    tools: ServiceClient | None,
    kb: ServiceClient | None,
    models: ServiceClient | None,
) -> KernelAgents | None:
    """The agent port the worker hands the engine, built as create_app builds a chat turn's ports; None when no model
    is configured (an agent step then fails with that reason)."""
    catalog = load_catalog(
        settings.seed_dir,
        settings.agents_seed_file,
        tool_search=settings.feature_flags.on("tool_search"),
        tool_search_above=settings.tool_search_above,
        tool_search_tokens=settings.tool_search_tokens,
        max_builtin_calls=settings.max_builtin_calls,
    )
    through: ModelsServiceModels | None = None
    if settings.models_url and settings.models_key is not None:
        through = ModelsServiceModels(settings.models_url, settings.models_key.get_secret_value())
        model = through.model_for(settings.model_alias)
    else:
        try:
            model = build_model(settings)
        except NoModelKeyError:
            return None
    # Through models-service each call names its budget; `models` is the worker's client for it.
    budgets = gateway_budgets(models, db) if through is not None else None
    directory: ToolDirectory = ToolsOperations(tools) if tools is not None else CatalogTools(catalog)
    inner = GatewayToolExecutor(gateway, directory) if gateway is not None else LocalToolExecutor(catalog)
    # A failed call reaches the model in words, its code kept on the call log (error_words.py).
    executor = WordedTools(inner)
    knowledge: Knowledge = KbService(kb) if kb is not None else NoKnowledgeService()
    ports = KernelPorts(
        model=budgeted(model, budgets, settings.model_alias, headers=through is not None),
        tools=executor,
        knowledge=knowledge,
        models=BudgetedSource(through, budgets) if through is not None else None,
    )
    return KernelAgents(
        db,
        catalog,
        ports,
        directory,
        settings.model_alias,
        budgets=budgets,
        agent_loop=settings.feature_flags.on("agents_v2"),
    )
