"""How a waiting workflow step is resumed: one deduped resume row per pause, written by a review decision, a
signed callback or a service event, whichever comes first; and the callback's token.

A resume row is keyed `resume:{run}:{node}:{iteration}`, so a second resume of the same pause finds the first and
changes nothing; the worker drops a row meant for a pause the run has already left (its interrupt id). The callback
token is derived when the step parks and derived again to check, never stored, like the approval token minted at the
call: an HMAC over the run, step, pass, interrupt, tenant, team and expiry with a key derived from the session-token
key.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from ops_engine.compiler import shown
from ops_engine.definition import FINISHED_BY_KIND, Finisher, finished_by, parse
from ops_engine.store import DefinitionStore, RunRow, RunStore, WorkQueue
from ops_engine.store.clock import now_iso
from ops_policy.tokens import HmacSigner
from ops_service_kit.http import Json
from ops_service_kit.logging import get_logger

from ..store.engine import AsyncEngine, EngineTransactions
from ..store.events import EventLog

RESUME_PURPOSE = "workflow-resume"

_log = get_logger("ops_agents.engine_resume")


def resume_key(run_id: str, waiting: Json) -> str:
    # An agent step that stops for a second review in one pass names which one, so its decision is a new row.
    payload = waiting.get("payload")
    pause = cast(Json, payload).get("pause") if isinstance(payload, dict) else None
    return f"resume:{run_id}:{waiting['node']}:{waiting['iteration']}" + (f":{pause}" if pause else "")


# The cancel reason of a run whose request was taken back: a decision on it is refused with why.
REQUEST_REVOKED = "request_revoked"


# What whoever sent an answer after the step's time limit is told (409 run_not_waiting).
TOO_LATE = "The time limit for this step has passed, so the run goes on without this answer."


class TimeLimitPassedError(Exception):
    """The pause takes no answer any more: its time limit fell due before this one, or the answer it had was taken
    back, as a late one and one to a revoked request are."""


async def limit_passed(db: AsyncEngine, run_id: str, waiting: Json) -> bool:
    """Whether the pause's time limit fell due with no answer queued before it, also while no worker has come to it
    yet."""
    queue = WorkQueue(EngineTransactions(db), owner="api", ttl=60.0)
    limit = await queue.time_limit(run_id, waiting)
    return limit is not None and limit.passed and await queue.answer(run_id, waiting) is None


async def enqueue_resume(
    db: AsyncEngine, run_id: str, waiting: dict[str, Any], resume: dict[str, Any]
) -> tuple[dict[str, Any], bool]:
    """The pause's one resume row, and whether this call wrote it (False: something resumed it first).
    TimeLimitPassedError when the pause takes no answer any more; none is left queued then."""
    # The row and the decided review keep no record of writes sent before the pause; the worker reads those from
    # the run's own wait when it resumes.
    payload = {
        "resume": shown(resume),
        "payload": shown(waiting.get("payload")),
        "at": now_iso(),
        "interruptId": waiting.get("interruptId"),
    }
    # Writing a row claims nothing, so the lease length the queue is built with plays no part here.
    queue = WorkQueue(EngineTransactions(db), owner="api", ttl=60.0)
    # Read before the write: a worker may use the limit up in between, and its moment is still needed then.
    limit = await queue.time_limit(run_id, waiting)
    if await limit_passed(db, run_id, waiting):
        raise TimeLimitPassedError(run_id)
    row, created = await queue.enqueue(run_id, "resume", resume_key(run_id, waiting), payload)
    if created and limit is not None and limit.before(cast(Json, row["payload"])):
        await queue.withdraw(str(row["dedupe_key"]))
        raise TimeLimitPassedError(run_id)
    if row["kind"] != "resume":
        raise TimeLimitPassedError(run_id)
    return row, created


async def withdraw_resume(db: AsyncEngine, dedupe_key: str) -> None:
    """Takes back a pause's resume row, by the key it was written under: the decision it holds was refused."""
    await WorkQueue(EngineTransactions(db), owner="api", ttl=60.0).withdraw(dedupe_key)


@dataclass(frozen=True)
class ResumeClaim:
    """What a callback token says: whose run, which pause, until when."""

    tenant: str
    team: str
    run_id: str
    node: str
    iteration: int
    interrupt_id: str
    expires_at: int


def _message(c: ResumeClaim) -> bytes:
    return "|".join([c.tenant, c.team, c.run_id, c.node, str(c.iteration), c.interrupt_id, str(c.expires_at)]).encode()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def resume_token(key: str, claim: ResumeClaim) -> str:
    """`<claim>.<signature>`: the claim names the pause so the route finds the run without a person's token."""
    head = _b64(json.dumps(claim.__dict__, separators=(",", ":")).encode())
    return f"{head}.{_b64(HmacSigner.derived(key, RESUME_PURPOSE).sign(_message(claim)))}"


class BadResumeToken(ValueError):
    """The token is not one this service signed, or it has expired."""


def read_token(key: str, token: str, *, now: float | None = None) -> ResumeClaim:
    """The claim a valid, unexpired token carries; BadResumeToken otherwise."""
    try:
        head, sig = token.split(".", 1)
        # A claim that is not an object fails here as any malformed token does (TypeError, so BadResumeToken).
        claim = ResumeClaim(**json.loads(_unb64(head)))
        signature = _unb64(sig)
    except (ValueError, TypeError, binascii.Error) as e:
        raise BadResumeToken("not a resume token") from e
    if not HmacSigner.derived(key, RESUME_PURPOSE).verify(_message(claim), signature):
        raise BadResumeToken("the signature does not match")
    if claim.expires_at < (time.time() if now is None else now):
        raise BadResumeToken("the token has expired")
    return claim


async def finishers(
    definitions: DefinitionStore, workflow_id: str, version: int | None, node: str, paused: Json
) -> frozenset[Finisher]:
    """Who may finish the step `node` a run waits at (ops_engine finished_by), by the version it pinned; a review step
    needs no version read."""
    if by := FINISHED_BY_KIND.get(str(paused.get("kind"))):
        return by
    pinned = await definitions.row(workflow_id, version)
    return parse(pinned.definition).finished_by(node, paused) if pinned is not None else finished_by(paused, None)


async def answers_by_link(definitions: DefinitionStore, run: RunRow) -> bool:
    """Whether a link answers `run` now: it is waiting on a step its pinned version answers that way."""
    if run.status != "waiting":
        return False
    waiting = run.waiting or {}
    paused = cast(Json, waiting.get("payload") or {})
    by = await finishers(definitions, run.workflow_id, run.version, str(waiting.get("node")), paused)
    return Finisher.LINK in by


async def answered_with(db: AsyncEngine, run_id: str, interrupt_id: str, resume: Json) -> bool:
    """Whether the pause named by `interrupt_id` was resumed with exactly `resume`: the same answer sent again, by a
    caller whose first reply got lost."""
    rows = [cast(Json, w["payload"]) for w in await RunStore(EngineTransactions(db)).work(run_id)]
    return any(r.get("interruptId") == interrupt_id and r.get("resume") == resume for r in rows if r)


def resume_link(key: str, *, tenant: str, team: str, run_id: str, waiting: Json, seconds: float) -> dict[str, str]:
    """The URL and token an outside system posts its result to, valid a day past the step's own limit."""
    claim = ResumeClaim(
        tenant=tenant,
        team=team,
        run_id=run_id,
        node=str(waiting["node"]),
        iteration=int(cast(int, waiting["iteration"])),
        interrupt_id=str(waiting["interruptId"]),
        expires_at=int(time.time() + seconds + 86400),
    )
    return {"url": f"/v1/runs/{run_id}/steps/{claim.node}/resume", "token": resume_token(key, claim)}


async def resumed(
    db: AsyncEngine, run_id: str, team_id: str, waiting: Json, resume: dict[str, Any], *, source: str
) -> bool:
    """Resumes a step parked on outside work (`source`: event or callback): writes the resume row, clears the wait,
    queues the run and records how it resumed; False when something resumed this pause first, and
    TimeLimitPassedError when its time limit has passed. Either is recorded as ignored, the second with that
    reason. A callback is recorded by the hash of its body, which tells two answers apart without keeping one."""
    runs, log = RunStore(EngineTransactions(db)), EventLog(db)

    async def ignored(**why: str) -> None:
        await log.append(
            thread_id=run_id, team_id=team_id, run_id=run_id, type_="resume_ignored",
            node=str(waiting["node"]), data={"source": source, **why},
        )  # fmt: skip

    try:
        _, created = await enqueue_resume(db, run_id, waiting, resume)
    except TimeLimitPassedError:
        await ignored(reason="time_limit")
        raise
    if not created:
        await ignored()
        return False
    await runs.unpark(run_id, str(waiting["node"]), int(cast(int, waiting["iteration"])))
    await runs.update(run_id, status="queued", waiting=None)
    data: Json = {}
    if "callback" in resume:
        body = json.dumps(resume["callback"], sort_keys=True, separators=(",", ":"))
        data = {"source": source, "bodyHash": hashlib.sha256(body.encode()).hexdigest()}
    await log.append(
        thread_id=run_id, team_id=team_id, run_id=run_id, type_=f"resumed_by_{source}",
        node=str(waiting["node"]), data=data,
    )  # fmt: skip
    return True


def _before(at: object, after: object) -> bool:
    """Whether the event happened at `at` before the refusal its wait names at `after`; False when either is unknown,
    so an event or a wait without a time wakes as it always has."""
    try:
        return datetime.fromisoformat(str(at)) < datetime.fromisoformat(str(after))
    except ValueError:
        return False


async def wake_parked(
    db: AsyncEngine, *, name: str, key: str, team_id: str, payload: Json, at: object = None
) -> list[str]:
    """Resumes every step of `team_id` parked on event `name` with correlation key `key`; the runs woken. A
    wait row whose run has moved on is cleared instead. `at`: when this delivery's event happened. A step parked by a
    refusal made after it keeps waiting: one person's sign-ins all share a key, and the relay can deliver an earlier
    one after a later call of theirs was refused, which would send that call again into the same refusal."""
    if not key:
        return []
    runs = RunStore(EngineTransactions(db))
    woken: list[str] = []
    for wait in await runs.waits_for(name, key):
        if wait["team_id"] != team_id:
            continue  # the team is the reporting service's token's, never another team's step
        run = await runs.row(str(wait["run_id"]))
        waiting = (run.waiting if run is not None else None) or {}
        if run is None or run.status != "waiting" or waiting.get("interruptId") != wait["interrupt_id"]:
            await runs.unpark(str(wait["run_id"]), str(wait["node_id"]), int(wait["iteration"]))
            continue
        if at is not None and _before(at, cast(Json, waiting.get("payload") or {}).get("after")):
            _log.info("event_older_than_wait", event_name=name, key=key, run_id=run.id)
            continue
        with suppress(TimeLimitPassedError):
            if await resumed(db, run.id, run.team_id, waiting, {"event": payload}, source="event"):
                woken.append(run.id)
    return woken
