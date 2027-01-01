"""Words added to a running reply, written straight to `thread_inbox` for the tests: the one place that says how such a
row is stored."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_agents.store.channels import thread_inbox
from ops_service_kit.http import Json

TEXT = "Only for May"
_KEY = "steer:"


def words_row(
    thread_id: str,
    turn: str,
    *,
    sender: str,
    words_id: str = "w1",
    text: str = TEXT,
    status: str = "waiting",
    place: str | None = None,
    run: str | None = None,
) -> Json:
    """The row of the words `sender` added to the reply `turn`; `place` and `run` once a run has taken them."""
    at = "2026-01-01T00:00:00+00:00"
    said: Json = {"text": text, "sender": sender, "turn": turn, "when": at, "place": place, "run": run, "reason": None}
    return {
        "thread_id": thread_id,
        "message_key": _KEY + words_id,
        "seq": 1,
        "kind": "steer",
        "payload": said,
        "status": status,
        "created_at": at,
    }


async def status_of(db: AsyncEngine, thread_id: str, words_id: str = "w1") -> str:
    q = sa.select(thread_inbox.c.status).where(
        thread_inbox.c.thread_id == thread_id, thread_inbox.c.message_key == _KEY + words_id
    )
    async with db.connect() as c:
        return str((await c.execute(q)).scalar_one())
