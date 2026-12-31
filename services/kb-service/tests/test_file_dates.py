"""The date a rule reads comes from Files: without it "modified after" would judge the time of the sync."""

from __future__ import annotations

from ops_files_client.testing import FakeFilesService
from ops_kb.files import FilesServiceIntake


async def test_a_file_in_files_service_is_described_with_the_date_it_was_uploaded(tenant: str) -> None:
    files = FakeFilesService(clean_on_write=("knowledge_source",)).client()
    intake = FilesServiceIntake(files)
    stored = await intake.put(tenant, "team_ops", b"fees", name="fees.txt", mime="text/plain", actor="x")
    described = await intake.describe(tenant, "team_ops", stored.file_id)
    assert described.uploaded_at is not None
