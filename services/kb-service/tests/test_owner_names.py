"""The owner a base shows, by failure mode: a stored user id or email shown as written instead of the person's name; a
member who has left shown as a stranger's id; free text typed into the owner field called "Former member"; and a
directory that is down turning every owner into "Former member" instead of showing what is stored."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import ServiceClient, dev_service_signer
from ops_kb.people import PlatformPeople, StaticPeople

from .conftest import kb_client
from .test_bases_and_sources import data

OWNERS = {
    "Held by id": "usr_builder",
    "Held by email": "Alex.Morgan@harborpine.example",
    "Left the firm": "gone@harborpine.example",
    "Held by a team": "Records team",
}
DIRECTORY = {"usr_builder": "Jordan Lee", "alex.morgan@harborpine.example": "Alex Morgan"}


async def test_an_owner_is_shown_by_name_and_one_who_has_left_by_former_member(
    engine: AsyncEngine, tenant: str
) -> None:
    async with kb_client(engine, tenant) as setup:
        for name, owner in OWNERS.items():
            data(await setup.post("/v1/knowledge-bases", json={"name": name, "owner": owner}), 201)
    async with kb_client(engine, tenant, people=StaticPeople(DIRECTORY)) as c:
        rows = data(await c.get("/v1/knowledge-bases"))["data"]
        listed = {b["name"]: b["ownerName"] for b in rows}
        detail = data(await c.get(f"/v1/knowledge-bases/{next(b['id'] for b in rows if b['name'] == 'Held by id')}"))
    assert listed == {
        "Held by id": "Jordan Lee",
        "Held by email": "Alex Morgan",
        "Left the firm": "Former member",
        "Held by a team": "Records team",
    }
    assert (detail["owner"], detail["ownerName"]) == ("usr_builder", "Jordan Lee")


async def test_a_directory_that_cannot_answer_leaves_the_stored_owner_shown(engine: AsyncEngine, tenant: str) -> None:
    """Not "Former member": that would call every owner gone because platform-service was restarting."""
    asked: list[Any] = []

    def down(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params.multi_items())
        raise httpx.ConnectError("refused", request=request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(down), base_url="http://platform")
    people = PlatformPeople(ServiceClient(http, dev_service_signer(), "kb", "platform", ["settings:view"]))
    async with kb_client(engine, tenant) as setup:
        data(await setup.post("/v1/knowledge-bases", json={"name": "Held by id", "owner": "usr_builder"}), 201)
    async with kb_client(engine, tenant, people=people) as c:
        listed = data(await c.get("/v1/knowledge-bases"))["data"]
    assert [(b["owner"], b["ownerName"]) for b in listed] == [("usr_builder", "usr_builder")]
    assert [("ids", "usr_builder")] in asked, "an id is asked for as an id, not as an email"
