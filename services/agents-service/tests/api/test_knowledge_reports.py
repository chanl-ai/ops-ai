"""A thumbs down on an answer that cited documents is queued for kb-service's list, with the question asked; a thumbs
up is not."""

from __future__ import annotations

import sqlalchemy as sa
from httpx import AsyncClient

from ops_agents.api.deps import Runtime
from ops_agents.store.outbox import REPORTED, WITHHELD, agents_outbox
from tests.api.test_chat import new_thread, send
from tests.api.test_chat_on_graph import QUESTION, stack

__all__ = ["stack"]


async def test_a_thumbs_down_queues_the_question_and_what_the_answer_cited(stack: tuple[AsyncClient, Runtime]) -> None:
    client, rt = stack
    thread = await new_thread(client)
    _, events = await send(client, thread["id"], {"content": QUESTION})
    url = f"/chat/threads/{thread['id']}/messages/{events[0]['messageId']}/feedback"
    for rating in ("up", "down"):
        assert (await client.put(url, json={"feedback": {"rating": rating, "reason": "Old"}})).status_code == 200
    assert rt.leases is not None
    async with rt.leases.engine.connect() as c:
        queued = (await c.execute(sa.select(agents_outbox.c.name, agents_outbox.c.payload))).all()
    assert [r.name for r in queued] == [REPORTED]
    assert queued[0].payload["question"] == QUESTION and queued[0].payload["cited"]


async def test_an_answer_withheld_for_want_of_a_source_queues_its_question(stack: tuple[AsyncClient, Runtime]) -> None:
    client, rt = stack
    thread = await new_thread(client)
    await send(client, thread["id"], {"content": "zzzz qqqq xxxx?"})
    assert rt.leases is not None
    async with rt.leases.engine.connect() as c:
        queued = (await c.execute(sa.select(agents_outbox.c.name, agents_outbox.c.payload))).all()
    assert [(r.name, r.payload["question"]) for r in queued] == [(WITHHELD, "zzzz qqqq xxxx?")]
    assert queued[0].payload["kbIds"]
