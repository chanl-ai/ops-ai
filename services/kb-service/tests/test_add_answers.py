"""What the answer to an add says about each file, so the person adding it can act on it."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import FilesServiceIntake

from .conftest import kb_client
from .files_fake import FakeFilesService
from .pdfs import HARDSHIP, RATES
from .test_add_existing_files import stored
from .test_bases_and_sources import data
from .test_sync import file_source


async def test_a_file_added_from_a_folder_says_the_copy_stored_without_one_is_still_there(
    engine: AsyncEngine, tenant: str
) -> None:
    fake = FakeFilesService()
    files = fake.client()
    async with kb_client(engine, tenant, files=FilesServiceIntake(files)) as client:
        src = await file_source(client)
        loose = await stored(fake, files, tenant, "fees.pdf", RATES)
        data(await client.post(f"/v1/sources/{src['id']}/files", json={"fileIds": [loose]}))
        east = await stored(fake, files, tenant, "fees.pdf", HARDSHIP)
        body = {"fileIds": [east], "names": {east: "east/fees.pdf"}}
        added = data(await client.post(f"/v1/sources/{src['id']}/files", json=body))
        held = data(await client.get(f"/v1/sources/{src['id']}"))["config"]["fileIds"]
    assert (added[0].get("beside"), added[0]["replaced"], held) == ("fees.pdf", False, [loose, east]), added
