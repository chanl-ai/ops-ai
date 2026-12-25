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
