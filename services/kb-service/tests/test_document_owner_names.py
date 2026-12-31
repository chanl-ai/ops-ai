"""The owner a document shows, by failure mode: a stored user id or email shown as written on a documents page, an item
reply or a written page; a member who has left shown as a stranger's id; a directory that is down turning every owner
into "Former member"; and the directory asked once per row, or while the request holds a transaction."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import ServiceClient, dev_service_signer
from ops_kb.people import PlatformPeople, StaticPeople
from ops_service_kit.request_timing import current

from .conftest import kb_client
from .test_bases_and_sources import data

PEOPLE = [
    {"id": "usr_builder", "email": "jordan.lee@harborpine.example", "name": "Jordan Lee"},
    {"id": "usr_alex", "email": "alex.morgan@harborpine.example", "name": "Alex Morgan"},
]
DIRECTORY = {p["id"]: p["name"] for p in PEOPLE}
BASE = {"name": "Teller procedures", "owner": "usr_builder"}


async def written(c: httpx.AsyncClient, kb_id: str, title: str, owner: str) -> dict[str, Any]:
    """A page written into the base, then held by `owner`; the reply to the owner change."""
    body = {"title": title, "text": f"## {title}\n\nThe rule for {title} is written here."}
    made = data(await c.post(f"/v1/knowledge-bases/{kb_id}/pages", json=body), 201)
    return data(await c.put(f"/v1/items/{made['id']}/owner", json={"owner": owner}))


def directory_down(asked: list[Any]) -> PlatformPeople:
    def refuse(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params.multi_items())
        raise httpx.ConnectError("refused", request=request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(refuse), base_url="http://platform")
    return PlatformPeople(ServiceClient(http, dev_service_signer(), "kb", "platform", ["settings:view"]))


async def test_a_documents_owner_is_shown_by_name_on_every_route_that_returns_it(
    engine: AsyncEngine, tenant: str
) -> None:
    async with kb_client(engine, tenant, people=StaticPeople(DIRECTORY)) as c:
        kb = data(await c.post("/v1/knowledge-bases", json=BASE), 201)
        body = {"title": "Cash drawer limits", "text": "## Drawer limit\n\nA drawer holds at most 5,000 dollars."}
        page = data(await c.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=body), 201)
        row = data(await c.get(f"/v1/knowledge-bases/{kb['id']}/documents"))["data"][0]
        detail = data(await c.get(f"/v1/items/{page['id']}"))
        held = data(await c.put(f"/v1/items/{page['id']}/owner", json={"owner": "Records team"}))
        in_source = data(await c.get(f"/v1/sources/{page['sourceId']}/items"))["data"][0]
    assert [(x["owner"], x["ownerName"]) for x in (page, row, detail)] == [("usr_builder", "Jordan Lee")] * 3
    assert [(x["owner"], x["ownerName"]) for x in (held, in_source)] == [("Records team", "Records team")] * 2


async def test_a_documents_owner_who_has_left_reads_former_member(engine: AsyncEngine, tenant: str) -> None:
    async with kb_client(engine, tenant, people=StaticPeople(DIRECTORY)) as c:
        kb = data(await c.post("/v1/knowledge-bases", json=BASE), 201)
        await written(c, kb["id"], "Vault hours", "gone@harborpine.example")
        rows = data(await c.get(f"/v1/knowledge-bases/{kb['id']}/documents"))["data"]
    assert [(x["owner"], x["ownerName"]) for x in rows] == [("gone@harborpine.example", "Former member")]


async def test_a_directory_that_cannot_answer_leaves_a_documents_stored_owner_shown(
    engine: AsyncEngine, tenant: str
) -> None:
    """Not "Former member": that would call every owner gone because platform-service was restarting."""
    async with kb_client(engine, tenant, people=directory_down([])) as c:
        kb = data(await c.post("/v1/knowledge-bases", json=BASE), 201)
        await written(c, kb["id"], "Vault hours", "usr_builder")
        rows = data(await c.get(f"/v1/knowledge-bases/{kb['id']}/documents"))["data"]
    assert [(x["owner"], x["ownerName"]) for x in rows] == [("usr_builder", "usr_builder")]


async def test_a_page_of_documents_asks_the_directory_once_and_outside_a_transaction(
    engine: AsyncEngine, tenant: str
) -> None:
    asked: list[httpx.Request] = []
    held: list[int] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        timing = current()
        held.append(timing.db_tx_open if timing is not None else -1)
        wanted = {*request.url.params.get_list("emails"), *request.url.params.get_list("ids")}
        rows = [p for p in PEOPLE if p["id"] in wanted or p["email"] in wanted]
        return httpx.Response(200, json={"data": rows})

    http = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://platform")
    people = PlatformPeople(ServiceClient(http, dev_service_signer(), "kb", "platform", ["settings:view"]))
    async with kb_client(engine, tenant, people=people) as c:
        kb = data(await c.post("/v1/knowledge-bases", json=BASE), 201)
        for title, owner in [
            ("Vault hours", "usr_builder"),
            ("Wire cutoff", "Alex.Morgan@harborpine.example"),
            ("Drawer limits", "gone@harborpine.example"),
        ]:
            await written(c, kb["id"], title, owner)
        asked.clear()
        held.clear()
        rows = data(await c.get(f"/v1/knowledge-bases/{kb['id']}/documents"))["data"]
    assert sorted(x["ownerName"] for x in rows) == ["Alex Morgan", "Former member", "Jordan Lee"]
    assert [sorted(r.url.params.multi_items()) for r in asked] == [
        [
            ("emails", "alex.morgan@harborpine.example"),
            ("emails", "gone@harborpine.example"),
            ("emails", "james@harborpine.example"),  # who typed the three pages
            ("ids", "usr_builder"),
        ]
    ], "one request for the whole page, naming everyone on it once"
    assert held == [0], "asked with no transaction open"


async def test_a_typed_page_names_who_typed_it_and_keeps_the_bases_owner(engine: AsyncEngine, tenant: str) -> None:
    body = {"title": "Cash drawer limits", "text": "## Drawer limit\n\nA drawer holds at most 5,000 dollars."}
    people = StaticPeople({**DIRECTORY, "alex.morgan@harborpine.example": "Alex Morgan"})
    async with kb_client(engine, tenant, people=people) as jordan:
        kb = data(await jordan.post("/v1/knowledge-bases", json=BASE), 201)
        async with kb_client(engine, tenant, "alex.morgan@harborpine.example", people=people) as alex:
            page = data(await alex.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=body), 201)
            row = data(await alex.get(f"/v1/knowledge-bases/{kb['id']}/documents"))["data"][0]
            detail = data(await alex.get(f"/v1/items/{page['id']}"))
        # The same text sent again types nothing new, so it does not change who typed the page.
        again = data(await jordan.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=body), 201)
    assert [(x["typedByName"], x["ownerName"]) for x in (page, row, detail, again)] == [
        ("Alex Morgan", "Jordan Lee")
    ] * 4


async def test_a_typist_who_has_left_reads_former_member(engine: AsyncEngine, tenant: str) -> None:
    body = {"title": "Vault hours", "text": "## Vault hours\n\nThe vault opens at nine."}
    async with kb_client(engine, tenant, people=StaticPeople(DIRECTORY)) as c:
        kb = data(await c.post("/v1/knowledge-bases", json=BASE), 201)
        async with kb_client(engine, tenant, "gone@harborpine.example") as gone:
            data(await gone.post(f"/v1/knowledge-bases/{kb['id']}/pages", json=body), 201)
        rows = data(await c.get(f"/v1/knowledge-bases/{kb['id']}/documents"))["data"]
    assert [(x["typedBy"], x["typedByName"]) for x in rows] == [("gone@harborpine.example", "Former member")]
