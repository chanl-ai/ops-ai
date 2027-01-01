"""One kernel turn with no thread: the shared path for POST /test and each eval-run case."""

from __future__ import annotations

import time
from dataclasses import replace
from typing import cast

from ops_agent_kernel import judge
from ops_agent_kernel.events import TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.ports import ToolExecutor
from ops_agent_kernel.types import ToolGrant, TurnResult
from ops_agents.activities.catalog import AgentDefinition
from ops_agents.activities.overrides import limits_for
from ops_agents.activities.tool_directory import grants_for
from ops_agents.activities.tools import card_action
from ops_agents.graphs.common import needs_step_up, today
from ops_agents.graphs.handovers import Handovers, HandoverTools
from ops_agents.graphs.handovers import grants as handover_grants
from ops_agents.graphs.turn_requests import Bases, Differences, TurnIds, turn_request
from ops_contracts.chat import StepUsage
from ops_service_kit.errors import ApiError, ServiceUnavailable
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.ids import new_id

from ..store.agent_registry import AgentRow
from .agent_registry import definition_of, registry
from .deps import Runtime

# Enough of a cited passage to recognise it in the test panel; the full text is in the knowledge base.
QUOTE_CHARS = 280


def model_refusal(result: TurnResult) -> ApiError | None:
    """A turn the model endpoint refused answers with that refusal: 429 for a rate limit or budget, 403 for an alias
    not cleared for the data, 404 for an alias models-service no longer serves; anything else it refused is 503."""
    if result.error_status is None:
        return None
    error = ApiError(result.error or "The model call was refused.", code=result.error_code or "model_refused")
    error.status = result.error_status if result.error_status in (403, 404, 429) else 503
    return error


def _held(rt: Runtime, grant: ToolGrant) -> Json:
    """A tool the tested agent holds: whether a call pauses for a review (the kernel gates every grant that is not
    read-only or a workflow) and, from its approval template, at which gate. A test has no conversation, so no team
    is named as the one that decides."""
    tool = rt.catalog.tool(grant.name)
    tpl = tool.approval if tool else None
    out: Json = {"name": grant.name, "access": grant.access, "pauses": grant.gated}
    if grant.gated:
        out |= {"gate": tpl.gate if tpl else "Approval", "reviewers": "a reviewer"}
    return out


def _given(asked: tuple[str, ...], defn: AgentDefinition, alias: str) -> list[str]:
    """The bases an eval case names, cut to the ones its agent may search. A case names its bases as data, so one
    outside the agent's is dropped here rather than refused as a chat override is (overrides.py), and a case left with
    none searches none, never the agent's defaults. An agent set to search every base of its team may be tested on any
    of them (kb-service keeps it to the team)."""
    if defn.all_team_knowledge:
        return list(dict.fromkeys(asked))
    allowed = limits_for(defn, alias).allowed_knowledge_base_ids
    return [k for k in dict.fromkeys(asked) if k in allowed]


async def one_test_turn(
    rt: Runtime,
    agent_id: str,
    message: str,
    *,
    row: AgentRow,
    collections: tuple[str, ...] | None = None,
) -> Json:
    """The same one-turn harness POST /v1/agents/{id}/test uses. Eval-runs call this per case; a case's `collections`
    are cut to the bases the agent's limits allow, as a thread's choice is, so a case never searches a base the agent
    was not given (one naming only such bases searches none)."""
    if rt.ports is None:
        raise ServiceUnavailable(rt.model_error or "No model is configured.", code="model_unavailable")
    reg = registry(rt)
    defn = definition_of(agent_id, row.version, (await reg.version(agent_id, row.version)).spec)
    targets = {i: a.name for i in defn.handoffs if i != defn.id and (a := rt.catalog.agent(i)) is not None}
    return await defined_turn(rt, defn, message, collections=collections, targets=targets)


async def defined_turn(
    rt: Runtime,
    defn: AgentDefinition,
    message: str,
    *,
    collections: tuple[str, ...] | None = None,
    targets: dict[str, str] | None = None,
    tools: ToolExecutor | None = None,
) -> Json:
    """One turn of `defn`, saved or not, with no thread. With `targets` (agent id to name) the turn may hand over to
    one of them: the hand-over is reported under `handoff` with its target and message, and the target runs no turn.
    `tools` replaces the tool port (a try's, which never sends a write)."""
    if rt.ports is None:
        raise ServiceUnavailable(rt.model_error or "No model is configured.", code="model_unavailable")
    ports = rt.ports if tools is None else replace(rt.ports, tools=tools)
    granted = await grants_for(rt.directory(), defn.granted_tools())
    h: Handovers | None = None
    if targets:
        h = Handovers(max_handoffs=1)
        h.had.append(defn.id)
        ports = replace(ports, tools=HandoverTools(ports.tools, h, defn.id, frozenset(targets)))
        granted = [*granted, *handover_grants(targets)]
    settings = rt.catalog.settings_for(defn, rt.settings.model_alias)
    req = turn_request(
        settings=settings,
        tools=granted,
        ask=message,
        ids=TurnIds(turn_id=new_id("turn"), run_id=new_id("run")),
        bases=Bases(
            _given(collections, defn, rt.settings.model_alias) if collections else defn.default_kb_ids,
            defn.all_team_knowledge,
        ),
        # The spec's own loop, as a live turn runs it: under the automatic loop a write waits for a plan.
        differ=Differences(loop=defn.loop_settings(), today=today()),
    )
    started = time.perf_counter()
    result: TurnResult | None = None
    async for event in run_turn(req, ports):
        if isinstance(event, TurnFinished):
            result = event.result
    assert result is not None
    if (refused := model_refusal(result)) is not None:
        raise refused
    try:
        kb_names = {k.id: k.name for k in await rt.kbs().bases()} if req.kb_ids or result.citations else {}
    except ApiError:
        kb_names = {}
    out: Json = {
        "reply": result.text,
        "toolCalls": [
            {
                "name": c.tool,
                "input": str(c.input),
                "output": "" if c.output is None else str(c.output),
                "status": c.status,
                "access": c.access,
            }
            for c in result.tool_calls
        ],
        "citations": [
            {
                # The number the reply cites it by: only cited passages are kept, in the order first cited.
                "n": c.n,
                "source": c.passage.title,
                "section": c.passage.section,
                # The cited document and the version read, so the citation opens at its passage.
                "documentId": c.passage.document_id,
                "version": c.passage.version,
                "kbId": c.passage.kb_id,
                "kbName": kb_names.get(c.passage.kb_id, c.passage.kb_id),
                "page": c.passage.page,
                "pieceNumber": c.passage.piece_number,
                "quote": c.passage.text[:QUOTE_CHARS],
            }
            for c in result.citations
        ],
        "tookMs": round((time.perf_counter() - started) * 1000),
        "model": req.settings.model_alias,
        # What the turn spent, on the alias it ran on, so an eval run can price it (app/evals.py).
        "usage": StepUsage(
            calls=result.usage.requests,
            input_tokens=result.usage.input_tokens,
            output_tokens=result.usage.output_tokens,
            cached_input_tokens=result.usage.cached_input_tokens,
            model=req.settings.model_alias,
        ).model_dump(mode="json", by_alias=True),
        "knowledgeBases": [{"id": k, "name": kb_names.get(k, k)} for k in req.kb_ids],
        "tools": [_held(rt, g) for g in req.tools if g.server != "handovers"],
        # The kernel's LoadedSkill is a TypedDict of JSON values.
        "skills": cast(JsonList, result.skills),
        "guardrails": [{"name": g.get("name"), "version": g.get("version")} for g in result.guardrails_checked],
        "searched": bool(req.kb_ids),
        # What an eval's mode_in and output_matches checks read (domain/evals.turn_from_test).
        "modes": [m.mode for m in result.modes],
        "output": cast(JsonValue, result.output),
    }
    if result.error and not result.text.strip():
        # A turn that failed without a reply says why (an eval shows it as No reply, not a fail).
        out["error"] = result.error
    fired = result.guardrail if result.stop_reason == "guardrail" else None
    if fired is not None and fired.get("when") in ("before", "after"):
        out["blockedBy"] = {"name": fired["name"], "topic": fired["topic"], "when": fired["when"]}
        if fired["when"] == "before":
            out |= {"searched": False, "skills": []}
    asked: tuple[str, str] | None = getattr(h, "asked", None)
    if h is not None and asked is not None:
        out["handoff"] = {"to": asked[0], "toName": (targets or {}).get(asked[0], asked[0]), "message": asked[1]}
    if result.interrupt is not None:
        call = result.interrupt.pending_call
        tool = rt.catalog.tool(call.tool)
        tpl = tool.approval if tool else None
        out["wouldPause"] = {
            "gate": tpl.gate if tpl else result.interrupt.needed,
            "reviewers": "a reviewer",
            "tool": call.tool,
            "action": card_action(tpl, call.input) or result.interrupt.needed,
            "stepUp": await needs_step_up(rt.graph_deps, call.tool) if rt.graph_deps else False,
        }
    return out


async def judge_call(rt: Runtime, rubric: str, evidence: str, turn_alias: str) -> tuple[judge.Verdict, str]:
    """One judge call for an eval check (`app.evals.JudgeFn`), on the model the kernel would choose for it: `judge`
    through models-service, else the turn's own model. Answers the verdict and the alias its tokens are priced on."""
    if rt.ports is None:
        raise ServiceUnavailable(rt.model_error or "No model is configured.", code="model_unavailable")
    source = rt.ports.models
    turn_model = source.model_for(turn_alias) if source is not None else rt.ports.model
    found = await judge.verdict(judge.model_for(source, turn_model), rubric, evidence)
    return found, judge.JUDGE_ALIAS if source is not None else turn_alias
