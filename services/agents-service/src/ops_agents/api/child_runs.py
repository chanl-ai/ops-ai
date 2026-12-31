"""Workflows as agent tools, API side (docs/architecture/workflows-as-tools.md): the `WorkflowRunner` port an agent
turn reaches through `GraphDeps.workflows`.

A call finds or creates the child thread keyed by the tool call's idempotency key (`external_key`), so a turn
retried after a crash meets the same child; runs it under the child's own lease, exactly as a route would; and
returns its result, or a handle when it stopped at a review, which Cases and Reviews then show like any workflow.
A v2 workflow runs on the runner's queue instead: the call waits `ENGINE_WAIT_SECONDS` and answers with the run's state.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING, Any, cast

from ops_access import can
from ops_agent_kernel.ports import ToolOutcome, current_step, started
from ops_agent_kernel.types import EarlierRun, ToolGrant
from ops_contracts.skill_run import called_as
from ops_engine.starts import InputRefusedError, run_input
from ops_engine.store import TERMINAL, DefinitionRow, DefinitionStore, RunRow, RunStore
from ops_service_kit import narrow
from ops_service_kit.errors import ApiError, Conflict, Forbidden, NotFound, Unprocessable, ValidationFailed
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.ids import input_hash, new_id, now_iso
from ops_service_kit.logging import get_logger
from ops_store.retry import try_again

from ..activities.gateway import TEST, on_its_own_thread, outside_the_turn
from ..domain.turn_person import TURN_PERSON
from ..store.engine import DatabaseError, EngineTransactions
from ..store.events import EventLog
from ..store.graphs import StoredThread
from ..store.leases import LeaseHeldError
from ..store.tenancy import NoTenantError, current_team
from .auth import Principal, caller_of, person_email
from .deps import Runtime
from .engine_runs import REGISTRY, start_run
from .event_log import REVIEW_KINDS
from .run_kind import handed_on, kind_of
from .run_person import run_email
from .runs import as_thread_team, config, execute, graph_store, pending, require_graphs, resolve
from .workflow_registry import registry, thread_pin

if TYPE_CHECKING:
    from .engine_reviews import ReviewPayload

log = get_logger("ops_agents.api.child_runs")


def turn_email() -> str:
    """The email of the person the running turn acts for, empty when it acts for nobody. The one answer for its
    tool calls, the approvals they ask for, and the workflows and helpers it starts: the thread's person
    (RUN_PERSON), else the person whose request runs it."""
    person = TURN_PERSON.get()
    return run_email() or (person_email(person) if person is not None else "")


PERSON_REQUIRED = "person_required"


def refused_with_no_person(parent: StoredThread | None, team: str | None, what: str) -> ApiError | None:
    """Why a turn with no person, on thread `parent`, may not reach `what` (a workflow or an agent owned by `team`);
    None when it may. The one rule for such a turn, whatever it reaches: a chat turn whose person is not known (one
    resumed after a decision) reaches nothing; any other run (a scheduled or otherwise unattended agent run) acts as
    its agent, which reaches what its own team owns and what no team owns. Both teams are the server's: the thread's
    was set from its starter's token, the target's by its registry."""
    if parent is None:
        return None
    if parent.meta_object().get("chat"):
        return Forbidden(
            f"This conversation's person is not known to this turn, so it does not reach {what}; ask again.",
            code=PERSON_REQUIRED,
        )
    if team and team != parent.team_id:
        return Forbidden(
            f"A run with no person acts as its agent, in its own team, so it does not reach {what} of another team.",
            code="other_team",
        )
    return None


def lacks_only_a_person(refused: ApiError | None) -> bool:
    """Whether what the turn was `refused` (None: it was not) is refused for want of its person alone, so the agent
    itself still holds it."""
    return refused is None or refused.code == PERSON_REQUIRED


@contextmanager
def acting_for(person: Principal) -> Generator[None]:
    token = TURN_PERSON.set(person)
    try:
        yield
    finally:
        TURN_PERSON.reset(token)


def _parent_thread_id() -> str | None:
    """The thread of the graph run this call is inside, from its config; None outside a graph run."""
    try:
        from langgraph.config import get_config  # noqa: PLC0415 - only graph runs have one
    except ImportError:
        return None
    try:
        configurable: Mapping[str, object] = get_config().get("configurable") or {}
    except RuntimeError:
        return None
    return str(configurable.get("thread_id") or "") or None


# A definition's input is the email its nodes read (WorkflowState.email).
EMAIL_SCHEMA: Json = {
    "type": "object",
    "properties": {
        "sender": {"type": "string", "description": "Who the email is from"},
        "subject": {"type": "string"},
        "body": {"type": "string"},
    },
    "required": ["sender", "subject", "body"],
}


async def tell_parent(rt: Runtime, child: Mapping[str, JsonValue]) -> None:
    """A child an agent started has finished: its outcome goes on the parent thread as a `child_finished` event, which
    the conversation shows after the turn that started it. No model call; the person reads the outcome."""
    meta = narrow.an_object(child.get("meta") or {}, "thread meta")
    parent_id = meta.get("parentThreadId")
    parent = await graph_store(rt).thread_row(str(parent_id)) if parent_id else None
    if parent is None:
        return
    child_id = str(child["id"])
    _, graph = await resolve(rt, child_id)
    # Workflow state: the JSON a workflow's nodes write.
    values: Json = (await graph.aget_state(config(child_id))).values or {}
    if meta.get("startedBy") == "workflow":
        # A levy case: the parent case lists each child's outcome, read from its own meta.
        listed = narrow.entries(parent.meta_object().get("children"))
        entry: Json = {
            "threadId": child_id,
            "customerId": meta.get("customerId"),
            "subject": meta.get("subject"),
            "status": "finished",
            "outcome": values.get("status"),
            "hold": values.get("hold"),
            "note": values.get("note"),
        }
        others = [c for c in listed if narrow.an_object(c, "a listed child").get("threadId") != child_id]
        await graph_store(rt).merge_meta(parent.id, {"children": [*others, entry]}, lock=True)
        await write_children_back(rt, parent.id, child_id)
    await EventLog(graph_store(rt).engine).append(
        thread_id=parent.id,
        team_id=parent.team_id,
        run_id=None,
        type_="child_finished",
        data={
            "childThreadId": child_id,
            "workflow": child["graph"],
            "parentRunId": meta.get("parentRunId"),
            "outcome": values.get("status"),
        },
    )


async def write_children_back(rt: Runtime, parent_id: str, child_id: str) -> None:
    """Puts the children's current outcomes into the parent's checkpoint (`values.children`), under the parent's
    lease so the write carries a generation the fence accepts, as the node the parent finished at so no step is
    scheduled. A parent mid-run keeps its lease: the meta then holds the outcome and the state route reads it over
    the values, so nothing is lost; the next write-back carries it."""
    leases = rt.leases
    if leases is None:
        return
    from .hitl_facade import children_view  # noqa: PLC0415 - hitl_facade imports this module's neighbours

    run_id = f"run_child_{child_id[-12:]}"
    try:
        generation = await leases.acquire(parent_id, run_id)
    except LeaseHeldError:
        return
    try:
        row, graph = await resolve(rt, parent_id)
        snap = await graph.aget_state(config(parent_id))
        values: Json = snap.values or {}
        visited = list(cast(list[str], values.get("visited") or []))
        if not visited or snap.next:
            return  # not finished: its own run writes the state
        merged = children_view(values, row["meta"] or {})
        with as_thread_team(row):
            await graph.aupdate_state(
                config(parent_id, generation), {"children": merged}, as_node=visited[-1].split("@")[0]
            )
    finally:
        await leases.release(parent_id, run_id)


async def refusal(rt: Runtime, workflow: str) -> ApiError | None:
    """Why `workflow` cannot start now, as the registry says it (paused, deleted, never published, not a registry
    workflow); None when it can. A v2 workflow (workflow runner) can start while a version of it is live."""
    if await engine_workflow(rt, workflow) is not None:
        return None
    try:
        version = await thread_pin(rt, workflow)
    except ApiError as e:
        return e
    if version is None:
        return ValidationFailed(f"Workflow {workflow} is not published, so it cannot start.", code="not_published")
    return None


async def published_workflows(rt: Runtime) -> list[dict[str, Any]]:
    """The registry workflows a new thread can start on (live, published, not paused or deleted), with the name and
    description they are found by."""
    rows = await registry(rt).rows()
    # As dicts with the columns' names: the tool catalogue's and the skills' readers, and their test stand-ins.
    return [r.model_dump() for r in rows if r.status not in ("paused", "deleted") and r.published_version is not None]


# How long a turn waits for a v2 workflow it started to end or pause; past it the turn gets the run's handle. The
# reply's own limit (TurnRequest.deadline_seconds, 120) also covers the model calls and every other wait, and a reply's
# calls run one after the other: two full waits leave half of it to answer in.
ENGINE_WAIT_SECONDS = 30.0
# A turn nobody is in (a workflow's agent step, a schedule) waits this many times as long: no card shows its run and
# no next message reads it, so the result it does not wait for is lost to it.
ENGINE_UNATTENDED_WAITS = 3
ENGINE_POLL_SECONDS = 0.25
# Nothing more happens to a run in one of these until time passes or someone acts, so the turn stops waiting.
ENGINE_AT_REST = (*TERMINAL, "waiting", "stuck")

# What the agent reads with a run that has not ended, by what the run waited for. Kept in the call's output, first,
# because later messages may be sent only the start of that output (chat_history._shortened): in the past tense, since
# the run may have ended by then, and with what the agent must not do before the rest.
STILL_GOING = (
    "Do not start it again. The workflow run was still going when this call returned, with no result yet, and it may "
    "have ended since. It had not failed and had not finished."
)
WAITED_FOR = {
    "person": " It was waiting for a person, who answers it in Human Tasks.",
    "time": " It was waiting for a set time.",
    "runs": " It was waiting for other runs it started.",
    "event": " It was waiting for something outside the workflow.",
}
CARD_SHOWS = " Tell the person that this call's card shows its state."
STUCK = (
    "Do not start it again. The workflow run had stopped part-way when this call returned, with no result yet, and it "
    "may have ended since. It had not failed and had not finished: tell the person someone can retry it from the run's "
    "page."
)


def wait_seconds() -> float:
    """How long the running turn waits for a v2 workflow it started: the short wait with a person in it, who follows
    the run on the call's card, and `ENGINE_UNATTENDED_WAITS` times that with nobody."""
    return ENGINE_WAIT_SECONDS if turn_email() else ENGINE_WAIT_SECONDS * ENGINE_UNATTENDED_WAITS


# What a plan step is told of a run it names that the chat can no longer read.
RUN_GONE = "The workflow run can no longer be read."
# How an agent's grant names a workflow it may start.
GRANTED_AS = "workflow:"
# What a skill step is told when it calls its workflow with other inputs while the run it started still goes.
STEP_RUN_OPEN = (
    "Not run: this step already started this workflow and that run has not ended (run {run}). One step holds one "
    "run at a time; tell the person it still goes on."
)


async def _same_call(
    runs: RunStore, stored: DefinitionRow, arguments: Json, *, chat: str, step: str | None, key: str
) -> RunRow | ToolOutcome | None:
    """The run of `chat` this call meets instead of starting one: the run this very call made before (its key), else
    an unfinished run of the same workflow with the same input. A refusal when a skill step asks for other inputs
    while its own run is open. None when the call starts a run.

    `step` is the attempt at a skill step that makes the call. An open run it meets by the same input is that
    attempt's from then on, so the step passes on it once it ends; a call no skill step makes leaves it as it is."""
    if (made := await runs.by_key(stored.workflow_id, key)) is not None:
        return made
    try:
        asked = input_hash(narrow.json_object(run_input(stored.definition, arguments, REGISTRY)))
    except InputRefusedError:
        return None  # the start refuses it, with the field and the reason
    going = [r for r in await runs.of_chat(chat) if r.workflow_id == stored.workflow_id]
    for run in going:
        if input_hash(narrow.json_object(run.input)) == asked:
            if step is not None and run.chat_step != step:
                await runs.set_chat_step(run.id, step)
            return run
    if step is not None and (held := next((r for r in going if r.chat_step == step), None)) is not None:
        return ToolOutcome(ok=False, output={"error": STEP_RUN_OPEN.format(run=held.id)})
    return None


def waiting_for(payload: Json) -> str:
    """What a waiting run waits for, by its pause: `person`, `time`, `runs` (ones it started) or `event`."""
    from .engine_reviews import connect_wait  # noqa: PLC0415 - engine_reviews imports this module's users

    kind = payload.get("kind")
    if kind in REVIEW_KINDS or connect_wait(cast("ReviewPayload", payload)) is not None:
        return "person"
    return {"wait": "time", "children": "runs"}.get(str(kind), "event")


def run_outcome(run: RunRow) -> ToolOutcome:
    """A v2 run as the call that started it answers: its true state, a result only once it has one, and an error only
    when it failed. A run that has not ended is a call that worked."""
    out: Json = {"runId": run.id, "workflow": run.workflow_id, "status": run.status}
    if run.status == "succeeded":
        return ToolOutcome(ok=True, output=out | {"status": "finished", "outcome": run.output}, run_id=run.id)
    if run.status == "failed":
        return ToolOutcome(ok=False, output=out | {"error": run.error or "The workflow run failed."}, run_id=run.id)
    if run.status == "cancelled":
        return ToolOutcome(ok=False, output=out | {"error": "The workflow run was cancelled."}, run_id=run.id)
    waits: str | None = None
    if run.status == "waiting":
        payload = narrow.an_object((run.waiting or {}).get("payload") or {}, "a waiting step's payload")
        # A run whose own steps have ended waits with no step named: only runs it started are left.
        waits = waiting_for(payload) if run.waiting else "runs"
        out["waitingFor"] = waits
        if payload.get("kind") in REVIEW_KINDS:
            out |= {"status": "waiting_review", "reviewId": str(payload.get("step_id") or run.id)}
    note = STUCK if run.status == "stuck" else f"{STILL_GOING}{WAITED_FOR.get(waits or '', '')}{CARD_SHOWS}"
    out = {"note": note, **out}
    # A run that waits for a person is answered in Human Tasks, so the step that started it is done, though the run
    # has not ended. Any other wait (a set time, runs it started, something outside) holds the step as a run that
    # still goes does.
    named, person = f"workflow {run.workflow_id}, run {run.id}", waits == "person"
    return ToolOutcome(
        ok=True,
        output=out,
        for_model=out,
        not_ended=None if person else named,
        waits_for_person=named if person else None,
        run_id=run.id,
    )


async def engine_workflows(rt: Runtime) -> list[dict[str, Any]]:
    """The v2 workflows (workflow runner) the selected team can start, those with a live version, each described by its
    latest version; none on a database without the runner's tables."""
    try:
        found = await DefinitionStore(EngineTransactions(rt.db)).summaries(team=current_team())
        # The tool and catalog readers still read each summary as its stored mapping.
        return [d.model_dump() for d in found if d.current_stage == "live"]
    except (DatabaseError, NoTenantError) as e:
        if try_again(e):
            raise
        # v2 workflows are tenant rows; a caller with no tenant (a v1 path outside a request) offers v1 ones alone.
        return []


async def team_workflows(rt: Runtime) -> list[dict[str, Any]]:
    """Every v2 workflow the selected team holds, each described by its newest version, whatever its stage; none on a
    database without the runner's tables."""
    try:
        return [d.model_dump() for d in await DefinitionStore(EngineTransactions(rt.db)).summaries(team=current_team())]
    except (DatabaseError, NoTenantError) as e:
        if try_again(e):
            raise
        return []


async def engine_workflow(rt: Runtime, workflow: str) -> DefinitionRow | None:
    try:
        return await DefinitionStore(EngineTransactions(rt.db)).live(workflow, team=current_team())
    except (DatabaseError, NoTenantError) as e:
        if try_again(e):
            raise
        return None


def engine_input_schema(definition: Json) -> Json:
    """The trigger node's declared input schema, else any object."""
    for n in narrow.entries(definition.get("nodes")):
        node = narrow.an_object(n, "workflow node")
        if str(node.get("type", "")).startswith("ops.trigger."):
            schema = narrow.an_object(node.get("parameters") or {}, "node parameters").get("inputSchema")
            if isinstance(schema, dict):
                return schema
    return {"type": "object"}


def engine_tool_description(row: Mapping[str, JsonValue]) -> str:
    about = str(narrow.an_object(row.get("definition") or {}, "workflow definition").get("description") or "").strip()
    name = str(row.get("name") or row["workflow_id"])
    return f"{name}: {about} Starts the workflow and returns its outcome.".replace(":  ", ": ")


def workflow_tool_description(row: Mapping[str, JsonValue]) -> str:
    """What an agent reads to choose the workflow: its registry name and description, and what the call does."""
    about = str(row.get("description") or "").strip()
    return f"{row['name']}: {about} Starts the workflow on an email and returns its outcome.".replace(":  ", ": ")


def _started_by(parent_meta: Json) -> str:
    agent = f"agent:{parent_meta.get('agentId') or parent_meta.get('agentName') or 'agent'}"
    email = turn_email()
    return f"{email} via {agent}" if email else agent


async def run_child(rt: Runtime, thread_id: str, graph_input: Json, *, run_id: str, own_calls: bool = False) -> None:
    """Runs a child thread (a workflow or a specialist's turn) to its end or its first pause, inside the parent's tool
    call. A retried parent turn meets the child's existing run and reads its outcome instead of starting it again."""
    store = graph_store(rt)
    require_graphs(rt)
    assert rt.leases is not None
    try:
        generation = await rt.leases.acquire(thread_id, run_id)
    except LeaseHeldError as e:
        raise Conflict("That child run is already running.", code="run_active") from e
    if not await store.start_run(run_id, thread_id, "input", now_iso(), {"input": graph_input}, generation=generation):
        await rt.leases.release(thread_id, run_id)
        return
    await store.set_thread_status(thread_id, "busy", now_iso(), generation=generation)
    row, graph = await resolve(rt, thread_id)
    with on_its_own_thread(thread_id, run_id, generation) if own_calls else nullcontext():
        async for _ in execute(rt, row, graph, graph_input=graph_input, run_id=run_id, kind="input"):
            pass


class ChildRuns:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    async def _refused_for_person(
        self, workflow: str, team: str | None, parent_thread_id: str | None
    ) -> ApiError | None:
        """Why the turn's person may not start `workflow` (owned by `team`), or None when they may; for a turn with
        no person, `refused_with_no_person`."""
        person = TURN_PERSON.get()
        if person is None:
            parent = await graph_store(self.rt).thread_row(parent_thread_id) if parent_thread_id else None
            return refused_with_no_person(parent, team, f"workflow {workflow}")
        try:
            can(caller_of(person), "workflows", "run", team=team, what=f"workflow {workflow}")
        except Forbidden as e:
            return e
        return None

    async def refused_for_person(self, workflow: str, team: str | None) -> ApiError | None:
        """Why the turn's person may not start `workflow`, or None when they may: the Ops tools' check."""
        return await self._refused_for_person(workflow, team, None)

    async def _published(self, workflow: str) -> tuple[int, str] | None:
        """The registry's published version of `workflow` and its digest; None when it is not a registry workflow or is
        paused, deleted or never published."""
        try:
            version = await thread_pin(self.rt, workflow)
        except ApiError:
            return None
        stored = await graph_store(self.rt).version(workflow, version) if version is not None else None
        return (version, stored.digest) if version is not None and stored else None

    async def offers(self, granted: list[str]) -> list[ToolGrant]:
        # One the person may not start is not offered to the agent on their behalf.
        return [grant for grant, refused in await self._grants(granted) if refused is None]

    async def holds(self, granted: list[str]) -> set[str]:
        return {g.name for g, _ in await self._grants(granted)}

    async def _grants(self, granted: list[str]) -> list[tuple[ToolGrant, ApiError | None]]:
        """The workflows of `granted` that can start and that the turn is not refused, each with the refusal it gets for
        having no person, if any."""
        out: list[tuple[ToolGrant, ApiError | None]] = []
        rows = {r["id"]: r for r in await published_workflows(self.rt)}
        v2 = {r["workflow_id"]: r for r in await engine_workflows(self.rt)}
        parent_thread_id = _parent_thread_id()
        for name in granted:
            workflow = name.removeprefix(GRANTED_AS)
            row = rows.get(workflow)
            owner = (row or v2.get(workflow) or {}).get("team_id")
            refused = await self._refused_for_person(workflow, owner, parent_thread_id)
            if not lacks_only_a_person(refused):
                continue
            if row is None and workflow in v2:
                grant = ToolGrant(
                    name=called_as("workflow", workflow),
                    server="workflows",
                    description=engine_tool_description(v2[workflow]),
                    access="workflow",
                    input_schema=engine_input_schema(
                        narrow.an_object(v2[workflow]["definition"] or {}, "workflow definition")
                    ),
                )
                out.append((grant, refused))
                continue
            if row is None or await self._published(workflow) is None:
                continue  # unpublished, paused or unknown: the agent is not offered it
            grant = ToolGrant(
                name=called_as("workflow", workflow),
                server="workflows",
                description=workflow_tool_description(row),
                access="workflow",
                input_schema=EMAIL_SCHEMA,
            )
            out.append((grant, refused))
        return out

    async def run(
        self,
        *,
        workflow: str,
        arguments: Json,
        key: str,
        parent_thread_id: str,
        parent_run_id: str | None,
        graph_input: Json | None = None,
        meta: Json | None = None,
    ) -> ToolOutcome:
        store = graph_store(self.rt)
        pin = await self._published(workflow)
        stored = await engine_workflow(self.rt, workflow) if pin is None else None
        registry_row = (
            None
            if stored is not None
            else next((r for r in await published_workflows(self.rt) if r["id"] == workflow), None)
        )
        owner = stored.team_id if stored is not None else (registry_row or {}).get("team_id")
        # Checked again at the start, not only when offered: a model may name a tool it was never given.
        if (why := await self._refused_for_person(workflow, owner, parent_thread_id)) is not None:
            return ToolOutcome(ok=False, output={"error": why.message, "code": why.code})
        if stored is not None:
            return await self._run_engine(stored, arguments, key=key, parent_thread_id=parent_thread_id)
        if pin is None:
            why = await refusal(self.rt, workflow)
            message = why.message if why else f"Workflow {workflow} is not published, so it cannot start."
            return ToolOutcome(ok=False, output={"error": message, "code": why.code if why else "not_published"})
        parent = await store.thread_row(parent_thread_id)
        assert parent is not None, "a tool runs inside its parent's run"
        started_for = turn_email()
        thread_meta: Json = {
            "startedBy": "agent",
            # The person the asking turn acts for, beside the agent that started it.
            **({"startedFor": started_for} if started_for else {}),
            "agentName": parent.meta_object().get("agentName") or "an agent",
            **(meta or {}),
            "parentThreadId": parent_thread_id,
            "parentRunId": parent_run_id,
            **await handed_on(store, parent),
        }
        row, created = await store.open_thread(
            new_id("gth"),
            workflow,
            thread_meta,
            parent.team_id,
            now_iso(),
            external_key=f"tool:{key}",
            parent_thread_id=parent_thread_id,
            version=pin[0],
            digest=pin[1],
        )
        thread_id = row.id
        if created:
            await self._run(
                thread_id,
                graph_input or {"email": arguments},
                run_id="run_" + hashlib.sha256(key.encode()).hexdigest()[:16],
            )
        return await self._outcome(workflow, thread_id)

    async def of_chat(self, chat_id: str, *, since: str | None, ids: Sequence[str]) -> list[EarlierRun]:
        """The v2 runs a chat started that its next reply reads (`RunStore.of_chat`), each as its call would answer
        now (`run_outcome`), with the skill step that made the call when one did. None on a database without the
        runner's tables."""
        try:
            # The main conversation's runs, also for a helper agent's turn on its own thread.
            chat = await self._chat_of(await graph_store(self.rt).thread_row(chat_id)) or chat_id
            found = await RunStore(EngineTransactions(self.rt.db)).of_chat(chat, since=since, ids=ids)
        except (DatabaseError, NoTenantError) as e:
            if try_again(e):
                raise
            return []
        runs: list[EarlierRun] = []
        for run in found:
            now = run_outcome(run)
            tool = called_as("workflow", run.workflow_id)
            runs.append(
                EarlierRun(
                    run.id,
                    tool,
                    now.ok,
                    now.output,
                    not_ended=now.not_ended,
                    waits_for_person=now.waits_for_person,
                    step=run.chat_step,
                    cancelled=run.status == "cancelled",
                )
            )
        # A run a plan step names that can no longer be read (deleted, or no longer this team's) has ended for the
        # step: it would otherwise wait on it for ever.
        read = {r.run_id for r in runs}
        runs += [EarlierRun(i, "", False, {"error": RUN_GONE}) for i in ids if i not in read]
        return runs

    async def withheld(self, granted: list[str]) -> list[str]:
        """One sentence for each granted, published workflow the turn's person may not run, for the model to say why
        it is not theirs to start. None for a turn with no person, which acts as its agent, and none on an embedded
        page, whose visitor is not told what the agent could do for somebody else. No sentence holds an id."""
        if TURN_PERSON.get() is None or await self.on_a_page():
            return []
        rows = {str(r["id"]): r for r in await published_workflows(self.rt)}
        v2 = {str(r["workflow_id"]): r for r in await engine_workflows(self.rt)}
        said: list[str] = []
        for name in granted:
            workflow = name.removeprefix(GRANTED_AS)
            row = v2.get(workflow) or rows.get(workflow)
            if row is None or (workflow not in v2 and await self._published(workflow) is None):
                continue  # unpublished, paused or unknown: nobody is offered it
            team = str(row.get("team_id") or "") or None
            if await self.refused_for_person(workflow, team) is None:
                continue
            said.append(
                f"{row.get('name') or 'A workflow with no name'}: the person in this chat may not run it; someone "
                "whose role runs workflows in its team can start it."
            )
        return said

    async def on_a_page(self, thread_id: str | None = None) -> bool:
        """Whether a turn of `thread_id`, the running turn's when not given, answers a chat on an embedded page,
        itself or as a helper asked in one."""
        thread_id = thread_id or _parent_thread_id()
        if thread_id is None:
            return False
        store = graph_store(self.rt)
        thread = await store.thread_row(thread_id)
        chat = await self._chat_of(thread)
        if thread is not None and chat is not None and chat != thread.id:
            thread = await store.thread_row(chat)
        return thread is not None and bool(thread.meta_object().get("deploymentId"))

    async def _chat_of(self, parent: StoredThread | None) -> str | None:
        """The main chat a call on thread `parent` belongs to: the thread itself when it is a chat, the chat at the
        root of its chain when a helper agent makes the call, else none."""
        if parent is None:
            return None
        meta = parent.meta_object()
        if meta.get("chat"):
            return parent.id
        root = narrow.json_object(meta.get("chain")).get("rootThreadId")
        if not isinstance(root, str) or root == parent.id:
            return None
        top = await graph_store(self.rt).thread_row(root)
        return top.id if top is not None and top.meta_object().get("chat") else None

    async def _run_engine(
        self, stored: DefinitionRow, arguments: Json, *, key: str, parent_thread_id: str
    ) -> ToolOutcome:
        """Starts a v2 workflow through the runner's queue and waits a while for a worker to end or pause it. The
        output carries the run id, so the chat links the run and follows it from there.

        Two things keep one ask from starting two runs. The run's key is the tool call's, so a turn replayed after a
        crash meets the run it made. And a run started from a chat remembers that chat on its own row, written with
        it: the same call again (the chat, the workflow, the input the trigger's schema makes of the arguments) while
        that run has not ended is answered with that run, however the reply that made it ended. The check and the
        write are one short transaction that holds the chat's thread row, so two same calls at one moment give one
        run; the wait for the run starts after it has committed. Other inputs start another run, except from a skill
        step whose present attempt has a run still open: one attempt, one run at a time."""
        parent = await graph_store(self.rt).thread_row(parent_thread_id)
        meta = parent.meta_object() if parent is not None else {}
        kind = await kind_of(graph_store(self.rt), parent) if parent is not None else TEST
        chat, step = await self._chat_of(parent), current_step()
        tx = EngineTransactions(self.rt.db)
        runs = RunStore(tx)
        run_key = f"tool:{key}"

        async def start(into: RunStore, chat_id: str | None = None, chat_step: str | None = None) -> RunRow:
            run, _ = await start_run(
                into,
                stored,
                team_id=(parent.team_id if parent is not None else "") or "local",
                # The live version, in the kind of the chat that asks: a test chat starts a test run.
                mode="test" if kind == TEST else "live",
                input=arguments,
                run_key=run_key,
                # A chat turn starts it as its person, through the agent; an unattended run as the agent alone.
                created_by=_started_by(meta),
                chat_id=chat_id,
                chat_step=chat_step,
            )
            return run

        try:
            if chat is None:
                run = await start(runs)
            else:
                async with tx.holding_thread(chat) as held:
                    within = RunStore(held)
                    met = await _same_call(within, stored, arguments, chat=chat, step=step, key=run_key)
                    if isinstance(met, ToolOutcome):
                        return met
                    run = met or await start(within, chat, step)
            # Told before the wait: a reply stopped while it waits still knows the run it started.
            started(run_outcome(run))
        except (Conflict, NotFound) as e:
            return ToolOutcome(ok=False, output={"error": e.message, "code": "not_published"})
        except Forbidden as e:
            return ToolOutcome(ok=False, output={"error": e.message, "code": e.code})
        except Unprocessable as e:
            # The arguments do not match the workflow's input: the agent reads which field and why, and may call again.
            return ToolOutcome(ok=False, output={"error": e.message, "code": e.code, "details": e.details})
        clock = asyncio.get_running_loop()
        until = clock.time() + wait_seconds()
        while run.status not in ENGINE_AT_REST and clock.time() < until:
            await asyncio.sleep(ENGINE_POLL_SECONDS)
            run = await runs.row(run.id) or run
        return run_outcome(run)

    async def _run(self, thread_id: str, graph_input: Json, *, run_id: str) -> None:
        # A workflow's run is read by its team, so it does not act in the asker's chat turn. A helper agent does.
        with outside_the_turn():
            await run_child(self.rt, thread_id, graph_input, run_id=run_id, own_calls=True)

    async def _outcome(self, workflow: str, thread_id: str) -> ToolOutcome:
        _, graph = await resolve(self.rt, thread_id)
        snap = await graph.aget_state(config(thread_id))
        values: Json = snap.values or {}
        base: Json = {"workflow": workflow, "threadId": thread_id}
        if pending(snap):
            # Decided in Cases and Reviews like any workflow review; the parent does not wait for it.
            return ToolOutcome(
                ok=True,
                output={"note": f"{STILL_GOING}{WAITED_FOR['person']}", **base}
                | {"status": "waiting_review", "reviewId": thread_id},
            )
        runs = await graph_store(self.rt).runs(thread_id)
        if runs and runs[-1].status == "error":
            return ToolOutcome(ok=False, output=base | {"status": "failed"})
        return ToolOutcome(ok=True, output=base | {"status": "finished", "outcome": values.get("status")})
