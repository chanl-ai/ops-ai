"""Who may use one knowledge base, by failure mode: a base kept for named people that a team member who is not named
still searches, asks, lists or edits; a person named to read only who can change the base; a base made with no member
list that stops being open to its team; and a stored member list the base's own detail does not show back. A base's
`access.members` is `{"mode": "all" | "named", "principals": [{"id": <user id>, "level": "edit" | "read"}]}`; `all` is
every member of the team, as every base was before the list existed. Tokens are minted and verified as
platform-service's are, so the role comes from the token's roles map."""

from __future__ import annotations

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from .test_bases_and_sources import data
from .test_ownership import _signed_in  # pyright: ignore[reportPrivateUsage]

TEAM = "team_ops"
DOMAIN = "harborpine.example"
ROLES = {TEAM: "builder"}
NAMED = {
    "members": {
        "mode": "named",
        "principals": [{"id": "usr_james", "level": "edit"}, {"id": "usr_nadia", "level": "read"}],
    }
}


def _person(engine: AsyncEngine, tenant: str, name: str) -> httpx.AsyncClient:
    return _signed_in(engine, tenant, f"{name}@{DOMAIN}", TEAM, ROLES)


async def _named_base(james: httpx.AsyncClient) -> str:
    made = data(
        await james.post("/v1/knowledge-bases", json={"name": "Vendor review", "access": NAMED, "owner": "james"}), 201
    )
    data(
        await james.post(f"/v1/knowledge-bases/{made['id']}/pages", json={"title": "Fees", "text": "Wire fee 25."}), 201
    )
    return made["id"]


async def _uses(client: httpx.AsyncClient, kb_id: str) -> dict[str, int]:
    """The status of each use of one base: search, ask, the documents list and an edit."""
    ask = {"kbIds": [kb_id], "question": "wire fee"}
    return {
        "search": (await client.post("/v1/knowledge-bases/search", json=ask)).status_code,
        "ask": (await client.post("/v1/knowledge-bases/answers", json=ask)).status_code,
        "documents": (await client.get(f"/v1/knowledge-bases/{kb_id}/documents")).status_code,
        "edit": (await client.patch(f"/v1/knowledge-bases/{kb_id}", json={"description": "Changed"})).status_code,
    }


async def test_a_team_member_not_named_on_a_base_is_refused_search_ask_documents_and_edit(
    engine: AsyncEngine, tenant: str
) -> None:
    async with _person(engine, tenant, "james") as james:
        kb_id = await _named_base(james)
        shown = data(await james.get(f"/v1/knowledge-bases/{kb_id}"))["access"]["members"]
    assert shown["mode"] == "named" and sorted((p["id"], p["level"]) for p in shown["principals"]) == [
        ("usr_james", "edit"),
        ("usr_nadia", "read"),
    ], shown
    async with _person(engine, tenant, "ravi") as ravi:
        assert await _uses(ravi, kb_id) == {"search": 403, "ask": 403, "documents": 403, "edit": 403}
    # The control: a named person with edit reads and edits the same base.
    async with _person(engine, tenant, "james") as james:
        control = await _uses(james, kb_id)
        assert (control["search"], control["documents"], control["edit"]) == (200, 200, 200), control


async def test_a_person_named_to_read_searches_the_base_but_cannot_edit_it(engine: AsyncEngine, tenant: str) -> None:
    async with _person(engine, tenant, "james") as james:
        kb_id = await _named_base(james)
    async with _person(engine, tenant, "nadia") as nadia:
        read = await _uses(nadia, kb_id)
        assert (read["search"], read["documents"]) == (200, 200), read
        page = {"title": "Late fees", "text": "Late fee 10."}
        refused = [
            await nadia.patch(f"/v1/knowledge-bases/{kb_id}", json={"description": "Changed"}),
            await nadia.post(f"/v1/knowledge-bases/{kb_id}/pages", json=page),
            await nadia.delete(f"/v1/knowledge-bases/{kb_id}"),
        ]
        assert [r.status_code for r in refused] == [403, 403, 403], [r.text for r in refused]


async def test_a_base_made_with_no_member_list_stays_open_to_its_whole_team(engine: AsyncEngine, tenant: str) -> None:
    async with _person(engine, tenant, "james") as james:
        made = data(await james.post("/v1/knowledge-bases", json={"name": "Branch manual", "owner": "james"}), 201)
        kb_id = made["id"]
        page = {"title": "Hours", "text": "Open nine to five."}
        data(await james.post(f"/v1/knowledge-bases/{kb_id}/pages", json=page), 201)
        members = data(await james.get(f"/v1/knowledge-bases/{kb_id}"))["access"]["members"]
    assert members == {"mode": "all", "principals": []}, members
    async with _person(engine, tenant, "ravi") as ravi:
        open_to_all = await _uses(ravi, kb_id)
    assert (open_to_all["search"], open_to_all["documents"], open_to_all["edit"]) == (200, 200, 200), open_to_all
