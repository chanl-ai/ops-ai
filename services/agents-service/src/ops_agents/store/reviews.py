"""Review decisions (migration 0012) and per-person approvals of a waiting call: the review service's tables until
hitl-service owns them."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, ClassVar, Final

import sqlalchemy as sa
from pydantic import Field, JsonValue
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_engine.journal import attempt_of, first_try
from ops_service_kit.http import Json, Out
from ops_service_kit.ids import now_iso
from ops_store import Guarantee
from ops_store.dialect import insert_ignore, lock_key
from ops_store.rows import rows
from ops_store.schema import TEAM_OWNED, TENANT_SCOPED
from ops_store.team_scope import team_visible

from .base import metadata
from .graphs import graph_threads
from .tenancy import RuntimeStore, current_tenant

review_decisions = sa.Table(
    "review_decisions",
    metadata,
    sa.Column("thread_id", sa.String(64), primary_key=True),
    sa.Column("decision_id", sa.String(64), primary_key=True),
    sa.Column("decision", sa.String(16), nullable=False),
    sa.Column("reason", sa.Text),
    sa.Column("decided_by", sa.String(200), nullable=False),
    sa.Column("decided_at", sa.String(32), nullable=False),
    sa.Column("review", sa.JSON, nullable=False),
    sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    sa.Column("run_id", sa.String(80)),
    sa.Column("resumed_at", sa.String(32)),
    sa.Column("tenant_id", sa.String(64), nullable=False, default=current_tenant, index=True),
    # The thread's team, so the policy holds the decision without reading its thread (migration 0073).
    sa.Column("team_id", sa.String(64), nullable=False),
    # A fingerprint of the step-up the decision was made under (api/auth.py step_up_ref), never the token.
    sa.Column("step_up_ref", sa.String(40)),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

review_approvals = sa.Table(
    "review_approvals",
    metadata,
    sa.Column("thread_id", sa.String(64), primary_key=True),
    sa.Column("step", sa.String(200), primary_key=True),
    sa.Column("approver", sa.String(200), primary_key=True),
    sa.Column("input_hash", sa.String(64), nullable=False),
    sa.Column("approved_at", sa.String(32), nullable=False),
    sa.Column("tenant_id", sa.String(64), nullable=False, default=current_tenant, index=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)


def _team_of(thread_id: str) -> Any:
    """The graph thread's team; another team's thread is not visible, so a write naming it has no team and is
    refused."""
    t = graph_threads
    return sa.select(t.c.team_id).where(t.c.id == thread_id, team_visible(t)).scalar_subquery()


def _stamp(at: str) -> str:
    """A checkpoint's time as `approved_at` is written, so the two compare as text."""
    moment = datetime.fromisoformat(at).astimezone(UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _of_step(thread_id: str, step: str, *, before: str | None) -> sa.Delete:
    a = review_approvals.c
    q = review_approvals.delete().where(a.thread_id == thread_id, a.step == step)
    return q.where(a.approved_at < before) if before else q


class DecisionOut(Out):
    """One recorded decision on a review: who decided what, and how its resume went."""

    thread_id: str
    decision_id: str
    decision: str
    reason: str | None
    decided_by: str
    decided_at: str
    # Empty where a decision was recorded with no view of its step.
    review: Json = Field(default_factory=dict[str, JsonValue])
    attempts: int
    run_id: str | None
    resumed_at: str | None
    step_up_ref: str | None
    team_id: str


_d = review_decisions.c
DECISION_COLUMNS = (
    _d.thread_id,
    _d.decision_id,
    _d.decision,
    _d.reason,
    _d.decided_by,
    _d.decided_at,
    _d.review,
    _d.attempts,
    _d.run_id,
    _d.resumed_at,
    _d.step_up_ref,
    _d.team_id,
)


# The key of a carried decision's review that names the helper agent's thread it was made on (hitl_facade._carry_up).
HELPER: Final = "helperThreadId"


class ApproverRow(Out):
    thread_id: str
    step: str
    approver: str


class ReviewStore(RuntimeStore):
    # A decision is one insert keyed by its interrupt (a second decision of the same interrupt changes nothing), and an
    # approval replaces the approver's row and reads the step's approvers in one transaction.
    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.CAS, Guarantee.TRANSACTION})

    async def latest_decisions(self, thread_ids: list[str] | None = None) -> dict[str, DecisionOut]:
        """The latest decision per thread."""
        q = sa.select(*DECISION_COLUMNS).where(team_visible(review_decisions)).order_by(_d.decided_at)
        if thread_ids is not None:
            q = q.where(_d.thread_id.in_(thread_ids))
        async with self.tx() as c:
            return {r.thread_id: r for r in await self._as_made(c, await rows(c, q, DecisionOut))}

    async def decisions_of(self, thread_id: str) -> dict[str, DecisionOut]:
        """Every decision on the thread, by interrupt id."""
        q = sa.select(*DECISION_COLUMNS).where(_d.thread_id == thread_id, team_visible(review_decisions))
        async with self.tx() as c:
            return {r.decision_id: r for r in await self._as_made(c, await rows(c, q, DecisionOut))}

    async def _as_made(self, c: AsyncConnection, found: list[DecisionOut]) -> list[DecisionOut]:
        """`found`, a decision carried from a helper agent's thread as it was made there. A row of the short form
        (`HELPER` and no review of its own) says only that the turn went on: what was decided, why and under which
        step-up is read from the helper's own decision, the last one made before the row."""
        short = {str(r.review[HELPER]): r for r in found if HELPER in r.review and "id" not in r.review}
        if not short:
            return found
        q = (
            sa.select(*DECISION_COLUMNS)
            .where(_d.thread_id.in_(list(short)), team_visible(review_decisions))
            .order_by(_d.decided_at)
        )
        own = await rows(c, q, DecisionOut)
        out: list[DecisionOut] = []
        for r in found:
            made = [o for o in own if o.thread_id == r.review.get(HELPER) and o.decided_at <= r.decided_at]
            if "id" in r.review or not made:
                out.append(r)
                continue
            last = made[-1]
            out.append(r.model_copy(update={k: getattr(last, k) for k in ("decision", "reason", "step_up_ref")}))
        return out

    async def record_decision(
        self,
        thread_id: str,
        decision_id: str,
        *,
        decision: str,
        reason: str | None,
        by: str,
        review: Json,
        step_up_ref: str | None = None,
    ) -> bool:
        """Records the decision of one interrupt; False when it already has one, which stands."""
        values = {
            "thread_id": thread_id,
            "decision_id": decision_id,
            "decision": decision,
            "reason": reason,
            "decided_by": by,
            "decided_at": now_iso(),
            "review": review,
            "attempts": 0,
            "tenant_id": current_tenant(),
            "team_id": _team_of(thread_id),
            "step_up_ref": step_up_ref,
        }
        async with self.tx() as c:
            keys = ["thread_id", "decision_id"]
            return (await c.execute(insert_ignore(c, review_decisions, values, keys=keys))).rowcount > 0

    async def update_decision(self, thread_id: str, decision_id: str, **values: Any) -> None:
        keys = (review_decisions.c.thread_id == thread_id, review_decisions.c.decision_id == decision_id)
        async with self.tx() as c:
            await c.execute(review_decisions.update().where(*keys).values(**values))

    async def approve(
        self,
        thread_id: str,
        step: str,
        approver: str,
        digest: str,
        *,
        needed: int,
        team_id: str | None = None,
        asked_at: str | None = None,
    ) -> list[str] | None:
        """`approve_in` in a transaction of its own."""
        async with self.tx() as c:
            return await self.approve_in(
                c, thread_id, step, approver, digest, needed=needed, team_id=team_id, asked_at=asked_at
            )

    async def approve_in(
        self,
        c: AsyncConnection,
        thread_id: str,
        step: str,
        approver: str,
        digest: str,
        *,
        needed: int,
        team_id: str | None = None,
        asked_at: str | None = None,
    ) -> list[str] | None:
        """Records `approver`'s approval of the call `step` with input `digest`, replacing any earlier approval of
        theirs on the step, and returns the approvers of this exact input in order. When `needed` is more than one, a
        second approval of the same input by the same person writes nothing: None while more people are needed, the
        approvers once enough have approved, so a decision whose next call failed can be sent again. `team_id` is the
        owning workflow run's team when `thread_id` is a run's id (an engine review); a graph thread's is read from
        the thread. With `asked_at`, only approvals given since the step was asked count."""
        mine = (
            review_approvals.c.thread_id == thread_id,
            review_approvals.c.step == step,
            review_approvals.c.approver == approver,
        )
        of_this_input = (
            sa.select(review_approvals.c.approver)
            .where(
                review_approvals.c.thread_id == thread_id,
                review_approvals.c.step == step,
                review_approvals.c.input_hash == digest,
                team_visible(review_approvals),
            )
            .order_by(review_approvals.c.approved_at)
        )
        asked = _stamp(asked_at) if asked_at else ""
        # One approval of a step at a time. Two people approving at once would each count only their own, so
        # neither would complete the step; one person approving twice at once would fail on the row's key.
        await lock_key(c, f"approval:{thread_id}:{current_tenant()}:{step}")
        if asked:
            await c.execute(_of_step(thread_id, step, before=asked))
        if needed > 1:
            approved = [str(r[0]) for r in await c.execute(of_this_input)]
            if approver in approved:
                return approved if len(approved) >= needed else None
        await c.execute(review_approvals.delete().where(*mine))
        await c.execute(
            review_approvals.insert().values(
                thread_id=thread_id,
                step=step,
                approver=approver,
                input_hash=digest,
                # Never before the asking, whose time another process's clock may have written.
                approved_at=max(now_iso(), asked),
                team_id=team_id or _team_of(thread_id),
            )
        )
        return [str(r[0]) for r in await c.execute(of_this_input)]

    async def start_over(self, thread_id: str, steps: Iterable[str], *, asked_at: str | None = None) -> None:
        """Removes the approvals of these calls, or with `asked_at` those given before then. A held call keeps its
        step name when its review is asked again, and each asking is approved on its own."""
        asked = _stamp(asked_at) if asked_at else None
        async with self.tx() as c:
            for step in sorted(set(steps)):
                await lock_key(c, f"approval:{thread_id}:{current_tenant()}:{step}")
                await c.execute(_of_step(thread_id, step, before=asked))

    async def withdraw(self, thread_id: str, step: str, approver: str) -> None:
        """Removes `approver`'s approval of the call `step`: the decision it was part of was refused."""
        a = review_approvals.c
        async with self.tx() as c:
            await c.execute(
                review_approvals.delete().where(a.thread_id == thread_id, a.step == step, a.approver == approver)
            )

    async def approvers(self, thread_id: str, step: str) -> list[str]:
        q = (
            sa.select(review_approvals.c.approver)
            .where(
                review_approvals.c.thread_id == thread_id,
                review_approvals.c.step == step,
                team_visible(review_approvals),
            )
            .order_by(review_approvals.c.approved_at)
        )
        async with self.tx() as c:
            return [str(r[0]) for r in await c.execute(q)]

    async def approvers_of(self, thread_ids: list[str]) -> dict[tuple[str, str], list[str]]:
        """Each named thread's approvers by (thread, step), earliest first, in one statement; `thread_ids` is bounded
        by the caller (a list's rows per source)."""
        if not thread_ids:
            return {}
        a = review_approvals.c
        q = (
            sa.select(a.thread_id, a.step, a.approver)
            .where(a.thread_id.in_(thread_ids), a.tenant_id == current_tenant(), team_visible(review_approvals))
            .order_by(a.approved_at)
        )
        found: dict[tuple[str, str], list[str]] = {}
        async with self.tx() as c:
            for r in await rows(c, q, ApproverRow):
                found.setdefault((r.thread_id, r.step), []).append(r.approver)
        return found

    async def approvals_by_step(self, thread_id: str) -> dict[str, list[str]]:
        q = (
            sa.select(review_approvals.c.step, review_approvals.c.approver)
            .where(review_approvals.c.thread_id == thread_id, team_visible(review_approvals))
            .order_by(review_approvals.c.approved_at)
        )
        out: dict[str, list[str]] = {}
        async with self.tx() as c:
            for step, approver in (await c.execute(q)).all():
                out.setdefault(str(step), []).append(str(approver))
        return out

    async def approvals_of_input(self, thread_id: str, step: str, digest: str) -> list[tuple[str, str]]:
        """(approver, approved at) for every approval of this exact input. A run's tool step is found by the step,
        whichever try asks: its review approved it under its first try's key, and an approval given again, under the
        key of the try that asked for it, takes the earlier one's place."""
        a, first = review_approvals.c, first_try(step)
        of_a_try = step.startswith(f"{thread_id}:") and (first != step or step.endswith(":1"))
        same = a.step.startswith(first[:-1], autoescape=True) if of_a_try else a.step == step
        q = sa.select(a.step, a.approver, a.approved_at).where(
            a.thread_id == thread_id, same, a.input_hash == digest, team_visible(review_approvals)
        )
        async with self.tx() as c:
            found = [r for r in (await c.execute(q)).all() if not of_a_try or first_try(r.step) == first]
        upto = [r for r in found if attempt_of(r.step) <= attempt_of(step)]
        latest = max((attempt_of(r.step) for r in upto), default=1)
        return [(str(r.approver), str(r.approved_at)) for r in upto if attempt_of(r.step) == latest]
