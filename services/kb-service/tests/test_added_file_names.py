"""Files keeps base names only, so a folder add gives each file's path when it adds it to a base."""

from __future__ import annotations

from typing import Any

import httpx

from ops_identity.fastapi import DEV_TEAM

from .conftest import intakes
from .pdfs import HARDSHIP, RATES, policy_pdf
from .test_bases_and_sources import data


async def test_two_files_of_one_base_name_added_under_their_folder_paths_are_two_documents(
    client: httpx.AsyncClient,
) -> None:
    made = {"name": "Branch fees", "owner": "james@harborpine.example"}
    kb = data(await client.post("/v1/knowledge-bases", json=made), 201)
    east, west = [
        (await intakes[client].put("t", DEV_TEAM, body, name="fees.pdf", mime="application/pdf", actor="james")).file_id
        for body in (RATES, HARDSHIP)
    ]
    body = {"fileIds": [east, west], "names": {east: "east/fees.pdf", west: "west/fees.pdf"}}
    added = data(await client.post(f"/v1/knowledge-bases/{kb['id']}/documents", json=body))
    items = data(await client.get(f"/v1/sources/{added['sourceId']}/items"))["data"]
    assert sorted(i["path"] for i in items) == ["east/fees.pdf", "west/fees.pdf"], items
    assert [(f["name"], f["replaced"]) for f in added["files"]] == [("east/fees.pdf", False), ("west/fees.pdf", False)]


async def _put(client: httpx.AsyncClient, body: bytes) -> str:
    stored = await intakes[client].put("t", DEV_TEAM, body, name="fees.pdf", mime="application/pdf", actor="james")
    return stored.file_id


async def _add(client: httpx.AsyncClient, kb_id: str, *ids: str, **names: str) -> dict[str, Any]:
    body = {"fileIds": list(ids), "names": names or None}
    return data(await client.post(f"/v1/knowledge-bases/{kb_id}/documents", json=body))


async def _paths(client: httpx.AsyncClient, source_id: str) -> list[str]:
    return sorted(i["path"] for i in data(await client.get(f"/v1/sources/{source_id}/items"))["data"])


async def _base_with_east(client: httpx.AsyncClient) -> tuple[str, str, str]:
    made = {"name": "Branch fees", "owner": "james@harborpine.example"}
    kb = data(await client.post("/v1/knowledge-bases", json=made), 201)["id"]
    east = await _put(client, RATES)
    added = await _add(client, kb, east, **{east: "east/fees.pdf"})
    return kb, east, added["sourceId"]


async def test_a_file_added_again_with_no_name_keeps_its_path_beside_one_of_the_same_base_name(
    client: httpx.AsyncClient,
) -> None:
    kb, east, source = await _base_with_east(client)
    plain = await _put(client, HARDSHIP)
    first = await _add(client, kb, plain)
    again = await _add(client, kb, east)
    assert [(f["name"], f["replaced"]) for f in first["files"] + again["files"]] == [
        ("fees.pdf", False),
        ("east/fees.pdf", False),
    ]
    data(await client.post(f"/v1/sources/{source}/sync"))
    assert await _paths(client, source) == ["east/fees.pdf", "fees.pdf"]


async def test_a_new_version_under_the_same_path_replaces_the_old_one_and_says_so(client: httpx.AsyncClient) -> None:
    kb, _, source = await _base_with_east(client)
    newer = await _put(client, HARDSHIP)
    added = await _add(client, kb, newer, **{newer: "east/fees.pdf"})
    assert [f["replaced"] for f in added["files"]] == [True]
    assert await _paths(client, source) == ["east/fees.pdf"]


async def test_an_add_told_not_to_replace_names_what_it_would_and_adds_nothing(client: httpx.AsyncClient) -> None:
    kb, east, source = await _base_with_east(client)
    newer = await _put(client, HARDSHIP)
    other = await _put(client, policy_pdf("Night safe", [("Hours", "It is emptied before eight.")]))
    body = {"fileIds": [other, newer], "names": {newer: "east/fees.pdf"}, "replace": False}
    for path in (f"/v1/knowledge-bases/{kb}/documents", f"/v1/sources/{source}/files"):
        res = await client.post(path, json=body)
        assert res.status_code == 409, res.text
        error = res.json()["error"]
        assert (error["code"], error["details"]) == ("would_replace", {"names": ["east/fees.pdf"]}), error
    held = data(await client.get(f"/v1/sources/{source}"))["config"]["fileIds"]
    assert held == [east]
    same = {"fileIds": [east, other], "names": {east: "east/fees.pdf"}, "replace": False}
    added = data(await client.post(f"/v1/knowledge-bases/{kb}/documents", json=same))
    assert [f["replaced"] for f in added["files"]] == [False, False]


async def test_a_replaced_file_added_again_under_a_folder_name_stands_beside_its_replacement(
    client: httpx.AsyncClient,
) -> None:
    made = {"name": "Office fees", "owner": "james@harborpine.example"}
    kb = data(await client.post("/v1/knowledge-bases", json=made), 201)["id"]
    east, west = await _put(client, RATES), await _put(client, HARDSHIP)
    source = (await _add(client, kb, east))["sourceId"]
    assert [f["replaced"] for f in (await _add(client, kb, west))["files"]] == [True]
    back = await _add(client, kb, east, **{east: "east/fees.pdf"})
    assert [f["replaced"] for f in back["files"]] == [False]
    data(await client.post(f"/v1/sources/{source}/sync"))
    assert await _paths(client, source) == ["east/fees.pdf", "fees.pdf"]


async def test_a_file_whose_content_the_base_holds_is_answered_as_held_and_names_that_document(
    client: httpx.AsyncClient,
) -> None:
    kb, east, _ = await _base_with_east(client)
    other = await _put(client, HARDSHIP)
    again = await _add(client, kb, east, other, **{east: "west/rates.pdf"})
    assert [(f["name"], f.get("alreadyHeld", False)) for f in again["files"]] == [
        ("east/fees.pdf", True),
        ("fees.pdf", False),
    ]


async def test_content_a_retired_document_holds_is_refused_with_how_to_bring_it_back(client: httpx.AsyncClient) -> None:
    """A copy of a retired document was said to be indexed already, though nothing answers from it."""
    kb, east, source = await _base_with_east(client)
    data(await client.post(f"/v1/sources/{source}/sync"))
    held = data(await client.get(f"/v1/sources/{source}/items"))["data"][0]["id"]
    assert (await _add(client, kb, east, **{east: "west/rates.pdf"}))["files"][0].get("retired") is None
    data(await client.put(f"/v1/items/{held}/retired", json={}))
    again = (await _add(client, kb, east, **{east: "west/rates.pdf"}))["files"]
    assert [(f["name"], f.get("alreadyHeld"), f.get("retired")) for f in again] == [("east/fees.pdf", True, True)]

    push = data(await client.post("/v1/sources", json={"type": "push", "name": "Desk", "kbIds": [kb]}), 201)["id"]
    text = {"title": "Night safe", "text": "The night safe is emptied before eight."}
    first = data(await client.post(f"/v1/sources/{push}/items", json={"name": "a", **text}))["item"]["id"]
    data(await client.put(f"/v1/items/{first}/retired", json={}))
    res = await client.post(f"/v1/sources/{push}/items", json={"name": "b", **text})
    assert (res.status_code, res.json()["error"]["code"]) == (400, "item_not_indexed"), res.text
    assert "a.md, which is retired. Restore a.md" in res.json()["error"]["message"], res.text


async def test_a_files_source_made_with_same_named_files_from_two_folders_holds_two_documents(
    client: httpx.AsyncClient,
) -> None:
    """Add source > Files with a folder: Files keeps base names only, so the create names each file by its folder
    path. Both `fees.pdf` files stay, each a document under its path, and neither is said to replace the other."""
    made = {"name": "Depot fees", "owner": "james@harborpine.example"}
    kb = data(await client.post("/v1/knowledge-bases", json=made), 201)
    east, west = [
        (await intakes[client].put("t", DEV_TEAM, body, name="fees.pdf", mime="application/pdf", actor="james")).file_id
        for body in (RATES, HARDSHIP)
    ]
    body = {
        "type": "file",
        "name": "Depot fee sheets",
        "owner": "james@harborpine.example",
        "kbIds": [kb["id"]],
        "fileIds": [east, west],
        "names": {east: "east/fees.pdf", west: "west/fees.pdf"},
    }
    src = data(await client.post("/v1/sources", json=body), 201)
    data(await client.post(f"/v1/sources/{src['id']}/sync"))
    items = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
    assert sorted(i["path"] for i in items) == ["east/fees.pdf", "west/fees.pdf"], items
    assert [f["replaced"] for f in src["files"]] == [False, False], src["files"]
