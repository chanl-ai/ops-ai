"""Files keeps base names only, so a folder add gives each file's path when it adds it to a base."""

from __future__ import annotations

import httpx

from ops_identity.fastapi import DEV_TEAM

from .conftest import intakes
from .pdfs import HARDSHIP, RATES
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
