"""The fake refuses what files-service refuses: a token that does not hold the route's `files:<action>`. A fake that
answers every call lets a service claim too few scopes in its tests and be refused only in a deployment."""

from __future__ import annotations

import pytest

from ops_files_client import FilesRefused
from ops_files_client.testing import FakeFilesService

pytestmark = pytest.mark.asyncio


async def test_a_write_with_only_files_view_is_refused() -> None:
    reader = FakeFilesService().client(scopes=["files:view"])
    with pytest.raises(FilesRefused) as refused:
        await reader.write(
            "t_1", "team_ops", b"hello", name="a.txt", mime="text/plain", purpose="knowledge_source", uploaded_by="u1"
        )
    assert (refused.value.status, refused.value.code) == (403, "scope_required"), refused.value
