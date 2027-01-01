"""The budgets a conversation or a workflow step spends from, kept by the model gateway (models-service), and the
headers every model call names them with (docs/design/agents-v2/model-gateway.md, "Budgets").

The gateway reserves each call against the budgets it names before the provider is called, records the answer under
the call's replay key, and answers a repeat of the same request under that key from the record without charging it
again. This module creates and updates a budget (`PUT /v1/models/budgets/{id}`), reads its spend back for the budget
card, and gives the kernel's endpoint the headers each call carries:

| Header | Chat turn | Workflow step |
|---|---|---|
| `X-Budget-Id` | `thread:<id>` of the chain's first thread, when it has one | `step:<run>:<node>`, when set |
| `X-Replay-Key` | `turn:<thread>:<task>` | `run:<run>:<node>:<iteration>` |
| `X-Call-Purpose` | set by the kernel per call: `turn`, `closing`, `check`, `judge` | the same |

A refused call (429 `budget_reached` or `check_cap_reached`) raises the kernel's `BudgetReachedError`. Only the thread
the chain started on makes the reply's closing call: a specialist's closing call is refused here, before it is sent,
because the gateway would admit one closing call under the specialist's own replay key.
"""

from __future__ import annotations

import contextlib
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from langgraph.config import get_config
from pydantic import ValidationError

from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.ports import BudgetReachedError, ModelSource
from ops_agent_kernel.types import TokenUsage
from ops_agents.graphs.common import emit
from ops_agents.graphs.metering import STEP_KEY, call_site
from ops_contracts.chat import StepUsage
from ops_identity import ServiceCallError, ServiceClient
from ops_metering import Budget, Exhausted, Totals
from ops_service_kit.http import Json
from ops_service_kit.ids import new_id
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import json_list, json_object
from ops_store import isolation

from ..store.chains import ChainStore
from ..store.tenancy import current_tenant

log = get_logger(__name__)

BUDGET_HEADER = "X-Budget-Id"
REPLAY_HEADER = "X-Replay-Key"
CREATED_BY = "agents:api/budgets.py"


def _int(value: object) -> int:
    return int(str(value or 0))


def thread_budget(thread_id: str) -> str:
    return f"thread:{thread_id}"


def step_budget(run_id: str, node: str) -> str:
    return f"step:{run_id}:{node}"


# The budget a workflow step's calls name, set by the agent step for the length of its turn (api/engine_agents.py).
STEP_BUDGET: ContextVar[str | None] = ContextVar("ops_agents_step_budget", default=None)


@contextmanager
def spending_from(budget_id: str | None) -> Generator[None]:
    token = STEP_BUDGET.set(budget_id)
    try:
        yield
    finally:
        STEP_BUDGET.reset(token)


def _caps(budget: Budget) -> Json:
    return {
        "maxCalls": budget.max_calls,
        "maxTokens": budget.max_tokens,
        "maxCostUsd": str(budget.max_cost) if budget.max_cost is not None else None,
    }


def _budget_of(row: Json) -> Budget:
    cost = row.get("maxCostUsd")
    return Budget(
        cast(int | None, row.get("maxCalls")),
        cast(int | None, row.get("maxTokens")),
        Decimal(str(cost)) if cost is not None else None,
    )


def _totals_of(usage: StepUsage) -> Totals:
    cost = Decimal(usage.cost or 0)
    return Totals(usage.calls, usage.input_tokens, usage.output_tokens, cost, usage.cached_input_tokens)


class GatewayBudgets:
    """The thread budgets of this tenant on the model gateway, through a service token with `models:budgets`; the
    graph meter (graphs/metering.py `Meter`) and the chat's budget card read and write them here."""

    def __init__(self, models: ServiceClient, chains: ChainStore) -> None:
        self.models = models
        self.chains = chains
        # Budgets known to exist, so a call asks the gateway once per thread whether to name one. Only a yes is kept:
        # a budget is never deleted while its thread runs.
        self.known: set[str] = set()

    async def _row(self, budget_id: str) -> Json | None:
        # The gateway holds budgets per tenant; a team reads only its own, as the ledger rows were team-scoped. Read
        # before the call: an in-process gateway (tests) enters its own caller's scope on this task.
        team = isolation.team()
        try:
            row = cast(Json, await self.models.get(f"/v1/models/budgets/{budget_id}"))
        except ServiceCallError as e:
            if e.status == 404:
                return None
            raise
        self.known.add(budget_id)
        if team is not None and row.get("teamId") not in (None, team):
            return None
        return row

    async def put(self, budget_id: str, kind: str, team_id: str, budget: Budget, *, parent: str | None = None) -> None:
        body: Json = {"kind": kind, "teamId": team_id, "createdBy": CREATED_BY, "parentId": parent, **_caps(budget)}
        await self.models.request("PUT", f"/v1/models/budgets/{budget_id}", json=body)
        self.known.add(budget_id)

    async def found(self, budget_ids: list[str]) -> list[Json]:
        """The budgets of `budget_ids` the tenant holds, in one read of at most 200 ids; an id with none is left out."""
        return cast(list[Json], await self.models.post("/v1/models/budgets/query", json={"ids": budget_ids}))

    async def spent(self, budget_id: str) -> tuple[Decimal, int]:
        """What a budget has spent at the gateway: its cost and its model calls."""
        row = await self._row(budget_id)
        if row is None:
            return Decimal(0), 0
        return Decimal(str(row.get("spentCostUsd") or 0)), int(str(row.get("spentCalls") or 0))

    async def budget(self, thread_id: str) -> Budget | None:
        row = await self._row(thread_budget(thread_id))
        return _budget_of(row) if row is not None else None

    async def set_budget(self, thread_id: str, budget: Budget) -> None:
        team = await self.chains.team_of(thread_id) or isolation.team()
        if team is None:
            raise LookupError(f"Thread {thread_id} has no team to hold its budget.")
        await self.put(thread_budget(thread_id), "thread", team, budget)

    async def update_budget(self, thread_id: str, budget: Budget) -> None:
        current = await self.budget(thread_id) or Budget()
        await self.set_budget(thread_id, current.updated(budget))

    async def totals(self, thread_id: str) -> Totals:
        """What the thread's chain has spent: every call that named its budget, its specialists' included. The
        gateway keeps one token total, shown as input tokens."""
        row = await self._row(thread_budget(thread_id))
        if row is None:
            return Totals()
        cost = Decimal(str(row.get("spentCostUsd") or 0))
        return Totals(_int(row.get("spentCalls")), _int(row.get("spentTokens")), 0, cost)

    async def exhausted(self, thread_id: str) -> Exhausted | None:
        row = await self._row(thread_budget(thread_id))
        limit = row.get("exhausted") if row is not None else None
        if row is None or limit is None:
            return None
        spent: dict[str, int | Decimal] = {
            "calls": _int(row.get("spentCalls")),
            "tokens": _int(row.get("spentTokens")),
            "cost": Decimal(str(row.get("spentCostUsd") or 0)),
        }
        caps = {"calls": row.get("maxCalls"), "tokens": row.get("maxTokens"), "cost": row.get("maxCostUsd")}
        cap = caps[str(limit)]
        return Exhausted(
            cast(Any, limit), spent[str(limit)], Decimal(str(cap)) if limit == "cost" else int(str(cap or 0))
        )

    async def totals_by_run(self, thread_id: str) -> dict[str | None, Totals]:
        """The thread's own answered calls summed per run, as the gateway's call log sums them (`byRun`) in one
        read: a refused call cost nothing and a replayed one was paid for once already. A call log that answers no
        `byRun` gives no sums, so nothing is shown for a run and never zeros. The same holds for one row that is
        not in the shape read here, as a models-service of another version may send: these sums are only shown (a
        reply, a run's trace, the runs list) and no budget is decided on them, so the read goes on without it."""
        # The sums count every matching call whatever the page holds, so the smallest page is asked for.
        params = {"threadId": thread_id, "outcome": "ok", "pageSize": 1}
        body = cast(Json, await self.models.get("/v1/models/calls", params=params))
        sums: dict[str | None, Totals] = {}
        unread = 0
        for row in map(json_object, json_list(body.get("byRun"))):
            run_id = row.get("runId")
            try:
                spent = _totals_of(StepUsage.model_validate(row.get("usage")))
            except (ValidationError, InvalidOperation):
                unread += 1
                continue
            if run_id is None or isinstance(run_id, str):
                sums[run_id] = spent
            else:
                unread += 1
        if unread:
            # A count alone: the error's text holds the row's values.
            log.warning("run_usage_unread", thread=thread_id, rows=unread)
        return sums

    async def named(self, thread_id: str) -> str | None:
        """The budget a call on `thread_id` names: the thread its chain started on, when that thread has one."""
        root = await self.chains.chain_root(thread_id)
        budget_id = thread_budget(root)
        if budget_id in self.known or await self._row(budget_id) is not None:
            return budget_id
        return None

    async def chain_root(self, thread_id: str) -> str:
        return await self.chains.chain_root(thread_id)


@dataclass(frozen=True)
class _Site:
    thread_id: str | None
    run_id: str | None
    node: str
    replay_key: str


def _site() -> _Site | None:
    """Where the request runs and the key its re-run repeats: a graph run's thread and task (a chat turn's own key
    when it set one), or a workflow step's id outside a graph run. None for a call that is neither."""
    call, key = call_site(), STEP_KEY.get()
    if call is None:
        if key is None:
            return None
        run, node = key.rsplit(":", 2)[:2] if key.count(":") >= 2 else (key, "-")
        return _Site(None, run or None, node, f"run:{key}")
    task = key
    if task is None:
        cfg = get_config()
        found = (cfg.get("configurable") or {}).get("checkpoint_ns") or (cfg.get("metadata") or {}).get(
            "langgraph_checkpoint_ns"
        )
        # A call with no task still names its budget; its key is its own, so it is never replayed.
        task = str(found) if found else new_id("task")
    return _Site(call.thread_id, call.run_id, call.node, f"turn:{call.thread_id}:{task}")


def gateway_budgets(models: ServiceClient | None, db: Any) -> GatewayBudgets | None:
    """The tenant's budgets on models-service, asked with the caller's client for it; None when the process has none
    (no service signing key)."""
    if models is None:
        return None
    scoped = replace(models, scopes=["models:budgets"], tenant=current_tenant, team=_no_team)
    return GatewayBudgets(scoped, ChainStore(db))


def _no_team() -> str | None:
    return None


class BudgetedModel:
    """The kernel's endpoint with each call naming its tenant, its budget and its replay key, and each answered call
    recorded on its step. `headers` is False for an endpoint that calls a provider directly, which is never sent
    them; its calls are then reported only, and no budget holds. With no `budgets` a call names no budget."""

    def __init__(
        self, wrapped: ModelEndpoint, budgets: GatewayBudgets | None, alias: str, *, headers: bool = True
    ) -> None:
        self.wrapped = wrapped
        self.budgets = budgets
        self.alias = alias
        self.headers = headers

    def endpoint(self) -> ModelEndpoint:
        return replace(self.wrapped, headers=self.call_headers if self.headers else None, answered=self.answered)

    async def call_headers(self, purpose: str) -> dict[str, str]:
        """The headers one call names, computed in the task that makes it."""
        return await self._named(purpose, _site())

    def answered(self, spent: TokenUsage, seconds: float) -> None:
        self._record(_site(), spent, seconds)

    async def _named(self, purpose: str, site: _Site | None) -> dict[str, str]:
        headers: dict[str, str] = {}
        with contextlib.suppress(isolation.NoTenantError):
            headers["X-Tenant-Id"] = isolation.tenant()
        budget_id: str | None = None
        if site is not None:
            headers[REPLAY_HEADER] = site.replay_key
            headers["X-Step-Id"] = site.node
            if site.run_id:
                headers["X-Run-Id"] = site.run_id
            if site.thread_id is not None:
                headers["X-Thread-Id"] = site.thread_id
                if self.budgets is not None:
                    if purpose == "closing" and await self.budgets.chain_root(site.thread_id) != (site.thread_id):
                        # A specialist returns what it has to the agent that asked it; only the chain's first thread
                        # closes the reply.
                        raise BudgetReachedError()
                    budget_id = await self.budgets.named(site.thread_id)
            else:
                budget_id = STEP_BUDGET.get()
        if budget_id is not None:
            headers[BUDGET_HEADER] = budget_id
        return headers

    def _record(self, site: _Site | None, spent: TokenUsage, seconds: float) -> None:
        if site is None or site.thread_id is None:
            return
        data: Json = {
            "alias": self.alias,
            "inputTokens": spent.input_tokens,
            "outputTokens": spent.output_tokens,
            "latencyMs": int(seconds * 1000),
        }
        if spent.cached_input_tokens is not None:
            data["cachedInputTokens"] = spent.cached_input_tokens
        emit("model_call", site.node, data)


def budgeted(
    endpoint: ModelEndpoint, budgets: GatewayBudgets | None, alias: str, *, headers: bool = True
) -> ModelEndpoint:
    """`endpoint` with each call's headers and its answer recorded (BudgetedModel)."""
    return BudgetedModel(endpoint, budgets, alias, headers=headers).endpoint()


class BudgetedSource:
    """Each alias's endpoint with each call's headers and its answer recorded (BudgetedModel)."""

    def __init__(self, models: ModelSource, budgets: GatewayBudgets | None) -> None:
        self.source = models
        self.budgets = budgets

    def model_for(self, alias: str) -> ModelEndpoint:
        return budgeted(self.source.model_for(alias), self.budgets, alias)


__all__ = [
    "BUDGET_HEADER",
    "REPLAY_HEADER",
    "STEP_BUDGET",
    "BudgetedModel",
    "BudgetedSource",
    "GatewayBudgets",
    "budgeted",
    "gateway_budgets",
    "spending_from",
    "step_budget",
    "thread_budget",
]
