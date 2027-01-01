"""Review decisions (migration 0012) and per-person approvals of a waiting call: the review service's tables until
hitl-service owns them."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, ClassVar, Final

import sqlalchemy as sa
from pydantic import Field, JsonValue
from sqlalchemy.ext.asyncio import AsyncConnection

from ops_service_kit.errors import Conflict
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

# A yes to a review is rows here, written together: one under the step of the call it sends, which the gateway reads
# (hash: the call's input); one under the review's own name (hash: the whole answer), which is what is counted; and,
# once enough people gave the same answer, one that says which answer that was.
ANSWER: Final = "review:"
AGREED: Final = ":agreed"
ANSWERED_OTHERWISE: Final = "This review was already decided with another answer, so yours was not used."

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


def _of_steps(thread_id: str, steps: list[str], *, before: str | None = None) -> sa.Delete:
    a = review_approvals.c
    q = review_approvals.delete().where(a.thread_id == thread_id, a.step.in_(steps))
    return q.where(a.approved_at < before) if before else q


async def _one_at_a_time(c: AsyncConnection, thread_id: str) -> None:
    """Holds the thread's approvals until the transaction ends. One lock for all its calls: a person who goes from one
    choice to another changes both, and two people who answer at once would each count only their own."""
    await lock_key(c, f"approval:{thread_id}:{current_tenant()}")


def agreeing(given: Iterable[tuple[str, str]]) -> list[str]:
    """Of people each with the hash of what they approved, those who approved the same: the most, or the earliest when
    as many approved something else."""
    by_hash: dict[str, list[str]] = {}
    for approver, digest in given:
        by_hash.setdefault(digest, []).append(approver)
    return max(by_hash.values(), key=len, default=list[str]())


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


class AnswerRow(Out):
    thread_id: str
    step: str
    approver: str
    input_hash: str


class ReviewStore(RuntimeStore):
    # A decision is one insert keyed by its interrupt (a second decision of the same interrupt changes nothing), and an
    # approval replaces the approver's answer and reads who else gave it in one transaction.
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
        review: str | None = None,
        answer: str | None = None,
        others: Iterable[str] = (),
    ) -> list[str] | None:
        """Records `approver`'s answer to a review: that they approve the call `step` with input `digest`. Returns the
        people who gave this same answer, in order. A person has one answer per review, so a new one takes the place of
        the one they gave before, on whichever of the review's calls (`others`) it was.

        `review` names the review and `answer` is the hash of all a person answered (the choice, its call and what they
        changed); left out, the call stands for both. When `needed` is more than one, the same answer given twice by
        one person writes nothing: None while more people are needed. Once enough people agree, their answer is the
        review's: it is returned to whoever gives it again, so a decision whose next call failed can be sent again, and
        another answer is refused (409 already_decided) and changes no row.

        `team_id` is the owning workflow run's team when `thread_id` is a run's id (an engine review); a graph thread's
        is read from the thread. With `asked_at`, only answers given since the review was asked count."""
        a = review_approvals.c
        given = f"{ANSWER}{review or step}"
        agreed_on = f"{given}{AGREED}"
        answer = answer or digest
        calls = sorted({step, *others})
        asked = _stamp(asked_at) if asked_at else ""
        so_far = (
            sa.select(a.step, a.approver, a.input_hash)
            .where(a.thread_id == thread_id, a.step.in_((given, agreed_on)), team_visible(review_approvals))
            .order_by(a.approved_at, a.approver)
        )
        async with self.tx() as c:
            await _one_at_a_time(c, thread_id)
            if asked:
                await c.execute(_of_steps(thread_id, [*calls, given, agreed_on], before=asked))
            found = [(str(r[0]), str(r[1]), str(r[2])) for r in await c.execute(so_far)]
            agreed = next((h for row, _, h in found if row == agreed_on), None)
            if agreed not in (None, answer):
                raise Conflict(ANSWERED_OTHERWISE, code="already_decided")
            same = [who for row, who, h in found if row == given and h == answer]
            if agreed and len(same) >= needed:
                return same
            if needed > 1 and approver in same and len(same) < needed:
                return None
            await c.execute(_of_steps(thread_id, [*calls, given]).where(a.approver == approver))
            people = [*(who for who in same if who != approver), approver]
            written = [(step, digest), (given, answer)]
            if len(people) >= needed:
                written.append((agreed_on, answer))
            # Never before the asking, whose time another process's clock may have written.
            at = max(now_iso(), asked)
            await c.execute(
                review_approvals.insert().values(
                    [
                        {
                            "thread_id": thread_id,
                            "step": row,
                            "approver": approver,
                            "input_hash": hashed,
                            "approved_at": at,
                            "team_id": team_id or _team_of(thread_id),
                        }
                        for row, hashed in written
                    ]
                )
            )
            return people

    async def start_over(
        self, thread_id: str, review: str, steps: Iterable[str], *, asked_at: str | None = None
    ) -> None:
        """Removes the answers to a review and the approvals of its calls, or with `asked_at` those given before then.
        A held call keeps its step name when its review is asked again, and each asking is approved on its own."""
        rows_of = [*sorted(set(steps)), f"{ANSWER}{review}", f"{ANSWER}{review}{AGREED}"]
        async with self.tx() as c:
            await _one_at_a_time(c, thread_id)
            await c.execute(_of_steps(thread_id, rows_of, before=_stamp(asked_at) if asked_at else None))

    async def withdraw(self, thread_id: str, review: str, step: str, approver: str) -> None:
        """Removes `approver`'s answer to a review, which sent the call `step`: the decision it was part of was
        refused, so nothing is agreed on either."""
        async with self.tx() as c:
            await _one_at_a_time(c, thread_id)
            mine = _of_steps(thread_id, [step, f"{ANSWER}{review}"])
            await c.execute(mine.where(review_approvals.c.approver == approver))
            await c.execute(_of_steps(thread_id, [f"{ANSWER}{review}{AGREED}"]))

    async def reopen(self, thread_id: str, review: str) -> None:
        """Lets a review take another answer again: enough people agreed, and the gateway then gave no token for it."""
        async with self.tx() as c:
            await _one_at_a_time(c, thread_id)
            await c.execute(_of_steps(thread_id, [f"{ANSWER}{review}{AGREED}"]))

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

    async def answers_of(self, thread_ids: list[str]) -> dict[tuple[str, str], list[tuple[str, str]]]:
        """Who answered each review of the named threads, by (thread, review): each person with the hash of their
        answer, earliest first, in one statement; `thread_ids` is bounded by the caller (a list's rows per source)."""
        if not thread_ids:
            return {}
        a = review_approvals.c
        q = (
            sa.select(a.thread_id, a.step, a.approver, a.input_hash)
            .where(
                a.thread_id.in_(thread_ids),
                a.step.startswith(ANSWER),
                a.tenant_id == current_tenant(),
                team_visible(review_approvals),
            )
            .order_by(a.approved_at, a.approver)
        )
        found: dict[tuple[str, str], list[tuple[str, str]]] = {}
        async with self.tx() as c:
            for r in await rows(c, q, AnswerRow):
                if not r.step.endswith(AGREED):
                    review = r.step.removeprefix(ANSWER)
                    found.setdefault((r.thread_id, review), []).append((r.approver, r.input_hash))
        return found

    async def approvals_by_step(self, thread_id: str) -> dict[str, list[str]]:
        """Who approved each call of the thread: the most people who approved one exact input of it."""
        a = review_approvals.c
        q = (
            sa.select(a.step, a.approver, a.input_hash)
            .where(a.thread_id == thread_id, team_visible(review_approvals))
            .order_by(a.approved_at, a.approver)
        )
        found: dict[str, list[tuple[str, str]]] = {}
        async with self.tx() as c:
            for step, approver, digest in (await c.execute(q)).all():
                if not str(step).startswith(ANSWER):
                    found.setdefault(str(step), []).append((str(approver), str(digest)))
        return {step: agreeing(given) for step, given in found.items()}

    async def approvals_of_input(self, thread_id: str, step: str, digest: str) -> list[tuple[str, str]]:
        """(approver, approved at) for every approval of this exact input."""
        a = review_approvals.c
        q = sa.select(a.approver, a.approved_at).where(
            a.thread_id == thread_id, a.step == step, a.input_hash == digest, team_visible(review_approvals)
        )
        async with self.tx() as c:
            return [(str(r.approver), str(r.approved_at)) for r in (await c.execute(q)).all()]
