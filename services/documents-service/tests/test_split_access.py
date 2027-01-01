"""A split's reads and its event, by failure mode: a person who may read splits but not the split's file reading the
file's pages and fields through the split (GET, a page move, or a segment read); and a split that ends without
split.finished, so a step parked on it waits until its time limit."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.store.extractions import service_outbox

from .conftest import Make, tenant_outbox
from .test_document_types import Prices
from .test_extractions import Floor
from .test_knowledge_file_rights import unticked_knowledge
from .test_splits import INITIAL, KINDS, PDF, Edge, all_read, move, pdf, settled, start, teach

BODY = pdf(*["Bank statement"] * 4, *["Pay stub"] * 2, "W-2")


async def test_a_person_who_cannot_read_the_file_reads_nothing_of_it_through_its_split(make: Make) -> None:
    s = make(Edge(BODY, INITIAL), Floor(0.8), Prices())
    kb = await s.files.client().write(
        s.tenant, "team_ops", BODY, name="packet.pdf", mime=PDF, purpose="knowledge_source", uploaded_by="kb"
    )
    await s.files.client(service="scanner", scopes=["files:decide"]).report_scan(
        s.tenant, kb.file.id, status="clean", engine="clamav"
    )
    async with s.client as c:
        await teach(c, *KINDS)
        sid = await start(c, kb.file.id)
        done = await settled(c, sid, all_read)
        assert all_read(done), done
        seg = done["segments"][0]["id"]
        unticked_knowledge(s)
        shown = await c.get(f"/v1/documents/splits/{sid}")
        listed = await c.get("/v1/documents/splits", params={"fileId": kb.file.id})
        differing = await c.get(f"/v1/documents/splits/{sid}/differences")
        moved = await move(c, sid, done["revision"], INITIAL)
        read = await c.post(f"/v1/documents/splits/{sid}/segments/{seg}/read")
    answers = (shown, listed, differing, moved, read)
    assert [r.status_code for r in answers] == [403] * 5, [r.text[:200] for r in answers]


async def test_a_finished_split_reports_split_finished_once_with_its_outcome(make: Make, engine: AsyncEngine) -> None:
    s = make(Edge(BODY, INITIAL), Floor(0.8), Prices())
    async with s.client as c:
        fid = await s.stored(BODY, name="packet.pdf", mime=PDF)
        await teach(c, *KINDS)
        sid = await start(c, fid)
        assert all_read(await settled(c, sid, all_read))
    o = service_outbox
    q = sa.select(o.c.event_key, o.c.team_id, o.c.payload).where(
        o.c.tenant_id == s.tenant, o.c.name == "split.finished"
    )
    rows = await tenant_outbox(engine, s.tenant, q)
    assert [(r["event_key"], r["team_id"]) for r in rows] == [(sid, "team_ops")], rows
    payload = rows[0]["payload"]
    assert (payload["status"], payload["fileId"], payload["documents"]) == ("done", fid, len(INITIAL)), payload
