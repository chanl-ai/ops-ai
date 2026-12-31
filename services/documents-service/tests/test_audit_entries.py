"""Reads, corrections and confirmations reach the account's one audit log, by failure mode: one that leaves no entry, an
entry that names neither the person, the file nor the fields, an entry that holds a value read from the file, and an
entry posted anywhere but platform-service's audit intake."""

from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.store import documents_relay
from ops_documents.store.extractions import service_outbox
from ops_store.audit import AUDIT_EVENT, AUDIT_ROUTE

from .conftest import OPS, Make, tenant_outbox
from .test_extractions import NOTICE, Floor
from .test_incomplete_replies import NOTICE_TYPE, Replies, cut, read
from .test_typed_corrections import MAYA, agents


async def test_a_read_and_what_a_person_changed_or_confirmed_are_entries_with_the_fields_and_no_value(
    make: Make, engine: AsyncEngine
) -> None:
    s = make(Replies(cut(), cut()).service(), Floor())
    async with s.client as c:
        assert (await c.post("/v1/document-types", json=NOTICE_TYPE, headers=OPS)).status_code == 201
        held = await read(c, await s.stored(NOTICE), documentTypeId="notice")
        body = {"corrections": [{"field": "invoice", "value": "NWF-88213"}], "enteredBy": MAYA, "checked": True}
        url = f"/v1/documents/extractions/{held['id']}/corrections"
        saved = await c.post(url, json=body, headers=agents(s.tenant, "documents:edit"))
        assert saved.status_code == 200, saved.text
    o = service_outbox
    q = sa.select(o.c.actor, o.c.payload).where(o.c.tenant_id == s.tenant, o.c.name == AUDIT_EVENT).order_by(o.c.id)
    entries = await tenant_outbox(engine, s.tenant, q)
    told = {e["payload"]["action"]: e for e in entries}
    assert len(entries) == 3 and set(told) == {"document.read", "document.corrected", "document.confirmed"}, entries
    assert {(e["payload"]["targetKind"], e["payload"]["targetId"]) for e in entries} == {("file", held["fileId"])}
    assert told["document.read"]["actor"] != MAYA
    assert told["document.corrected"]["actor"] == told["document.confirmed"]["actor"] == MAYA
    assert told["document.corrected"]["payload"]["detail"]["fields"] == ["invoice"]
    assert "amount" in told["document.confirmed"]["payload"]["detail"]["fields"]
    assert "NWF-88213" not in json.dumps([e["payload"] for e in entries])


async def test_an_audit_entry_is_posted_to_the_audit_intake_and_to_nobody_else(engine: AsyncEngine) -> None:
    posted: list[tuple[str, str]] = []

    class Client:
        def __init__(self, name: str) -> None:
            self.name = name

        async def post(self, path: str, body: dict[str, Any], **_: Any) -> None:
            posted.append((self.name, path))

    send = documents_relay(engine, {name: Client(name) for name in ("agents", "kb", "platform")}).send
    await send({"tenantId": "t", "body": {"name": AUDIT_EVENT, "teamId": "team_ops"}})
    assert posted == [("platform", AUDIT_ROUTE)]
