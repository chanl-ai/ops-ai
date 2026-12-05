"""Attaching a file a person may not read, by failure mode: agents-service reads an attachment with its own service
token, so a person whom knowledge search refuses reads a knowledge base's file by attaching the id a citation gave
them; and the check that closes it must still read their own attachment."""

from __future__ import annotations

from tests.api.test_chat_attachments import ASK, FEES, Rig
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.engine.test_lifecycle_rights import TENANT, person

# A builder whose role an admin took knowledge.view off: knowledge search refuses them.
NO_SEARCH = person("lena", "team_ops", "builder", unticked=(("knowledge", "view"),))


async def test_a_person_refused_knowledge_search_reads_no_knowledge_file_by_attaching_it(stack: Stack) -> None:  # noqa: F811
    """One file stored for a base, one a base's source uses (a `source` reference): each refused before its text is
    read; the person's own attachment is still read, and told as unread once a base uses it."""
    c, rt = stack
    rig = Rig(rt)
    made = await c.post("/chat/threads", json={"agentId": "ag_fraud", "kbIds": ["kb_people"]}, headers=NO_SEARCH)
    assert made.status_code == 201, made.text
    tid = made.json()["data"]["id"]
    stored = await rig.put("team_ops", "board-minutes.pdf", FEES, tenant=TENANT, purpose="knowledge_source")
    used = await rig.put("team_ops", "policy.pdf", FEES, tenant=TENANT)
    rig.files.references[used["fileId"]] = {("source", "src_1")}
    own = await rig.put("team_ops", "fees.pdf", FEES, tenant=TENANT)
    for kb_file in (stored, used):
        res = await c.post(
            f"/chat/threads/{tid}/messages", json={"content": ASK, "attachments": [kb_file]}, headers=NO_SEARCH
        )
        assert res.status_code == 403, (kb_file["name"], res.status_code, res.text[:200])
    assert not rig.documents.readings, rig.documents.readings
    res = await c.post(
        f"/chat/threads/{tid}/messages",
        json={"content": ASK, "attachments": [own]},
        headers={**NO_SEARCH, "Accept": "text/event-stream"},
    )
    assert res.status_code == 200 and set(rig.documents.readings) == {(own["fileId"], "auto")}, res.text[:200]
    # Their attachment joins a knowledge base later: the next turn says so and the conversation goes on.
    rig.files.references[own["fileId"]] = {("source", "src_2")}
    res = await c.post(
        f"/chat/threads/{tid}/messages",
        json={"content": "What did I attach?"},
        headers={**NO_SEARCH, "Accept": "text/event-stream"},
    )
    assert res.status_code == 200, res.text[:200]
    assert "fees.pdf" in res.text and "which you may not read" in res.text, res.text[-400:]
