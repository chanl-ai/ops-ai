"""Values a person typed over a read, saved in one call (POST .../corrections) by the workflow step that saves them, by
failure mode: the original or the person lost, a repeat doubling the history, the read still counting the typed fields
as to check, and a person's token writing values under someone else's name."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.store.extractions import service_outbox
from ops_identity import dev_service_signer, mint_service_token
from ops_identity.testing import TEST_TOKEN_TTL_S

from .conftest import OPS, Make, tenant_outbox
from .test_extractions import NOTICE, Floor
from .test_incomplete_replies import NOTICE_TYPE, Replies, cut, read

MAYA = "maya@harborpine.example"
TYPED = [{"field": "invoice", "value": "NWF-88213"}, {"field": "amount", "value": 1940.0}]


def agents(tenant: str, *scopes: str) -> dict[str, str]:
    token = mint_service_token(
        dev_service_signer(),
        service="agents",
        audience="documents",
        tenant_id=tenant,
        scopes=list(scopes),
        team_id="team_ops",
        ttl_s=TEST_TOKEN_TTL_S,
    )
    return {"Authorization": f"Bearer {token}"}


async def test_typed_values_show_on_the_read_as_corrections_by_the_person_and_a_repeat_adds_nothing(
    make: Make, engine: AsyncEngine
) -> None:
    s = make(Replies(cut(), cut()).service(), Floor())
    async with s.client as c:
        assert (await c.post("/v1/document-types", json=NOTICE_TYPE, headers=OPS)).status_code == 201
        held = await read(c, await s.stored(NOTICE), documentTypeId="notice")
        url = f"/v1/documents/extractions/{held['id']}/corrections"
        body = {"corrections": TYPED, "enteredBy": MAYA, "checked": True}
        saved = await c.post(url, json=body, headers=agents(s.tenant, "documents:edit"))
        assert saved.status_code == 200, saved.text
        await c.post(url, json=body, headers=agents(s.tenant, "documents:edit"))
        shown = (await c.get(f"/v1/documents/extractions/{held['id']}", headers=OPS)).json()["data"]
    o = service_outbox
    events = await tenant_outbox(
        engine, s.tenant, sa.select(o).where(o.c.tenant_id == s.tenant, o.c.name == "extraction.corrected")
    )
    rows = shown["corrections"]
    assert [(r["field"], r["original"], r["corrected"], r["correctedBy"]) for r in rows] == [
        ("invoice", None, "NWF-88213", MAYA),
        ("amount", None, 1940.0, MAYA),
    ], rows
    assert shown["fields"]["amount"]["value"] == 1940.0, shown["fields"]
    assert shown["needsReview"] == [], "the person checked the read: nothing waits for one"
    assert [e["actor"] for e in events if e["next_at"] is not None] == [MAYA], events


async def test_a_person_cannot_save_values_under_someone_elses_name(make: Make) -> None:
    s = make(Replies(cut(), cut()).service(), Floor())
    async with s.client as c:
        held = await read(c, await s.stored(NOTICE))
        url = f"/v1/documents/extractions/{held['id']}/corrections"
        named = await c.post(url, json={"corrections": TYPED, "enteredBy": MAYA}, headers=OPS)
        unscoped = await c.post(
            url, json={"corrections": TYPED, "enteredBy": MAYA}, headers=agents(s.tenant, "documents:view")
        )
    assert (named.status_code, named.json()["error"]["code"]) == (403, "entered_by_service_only"), named.text
    assert unscoped.status_code == 403, unscoped.text
