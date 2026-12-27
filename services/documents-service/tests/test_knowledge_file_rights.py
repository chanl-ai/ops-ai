"""Reading a knowledge base's file for a person who may not read knowledge, by failure mode: documents-service reads
Files with its own token, so a person holding the documents cells but not `knowledge.view` got a base's file's whole
text from its reading, read one service over from the Files route that refuses them; and the check that closes it must
still read a file of their own."""

from __future__ import annotations

from typing import Annotated

from fastapi import Header, Request

from ops_access import BUILTIN_GRIDS, encode_grid
from ops_identity import Principal, current_caller, current_principal
from ops_store import isolation
from tests.conftest import Make, Service


def unticked_knowledge(svc: Service) -> None:
    """A builder whose role an admin took knowledge.view off on the Roles page: knowledge search refuses them."""
    unticked(svc, "knowledge", "view")


def unticked(svc: Service, area: str, action: str) -> None:
    """A builder whose role an admin took one cell off on the Roles page."""
    kept = [g for g in BUILTIN_GRIDS["builder"] if (g[0], g[1]) != (area, action)]

    async def as_person(request: Request, x_team_id: Annotated[str | None, Header()] = None) -> Principal:
        p = Principal(
            kind="person", sub="usr_lena", email="lena@harborpine.example", name="lena", tenant_id=svc.tenant,
            team_id="team_ops", team_ids=["team_ops"], roles={"team_ops": "builder"}, scopes=[],
            auth_method="session", security_team="team_security",
            access={"team_ops": ["builder"]}, grids={"builder": encode_grid(kept)},
        )  # fmt: skip
        isolation.enter_caller(p, dev=False)
        return p

    svc.app.dependency_overrides[current_caller] = as_person
    svc.app.dependency_overrides[current_principal] = as_person


async def test_a_person_refused_knowledge_search_reads_no_knowledge_file_through_documents(make: Make) -> None:
    svc = make()
    writer = svc.files.client()
    kb = await writer.write(
        svc.tenant, "team_ops", b"Board minutes: the levy is settled.", name="board-minutes.txt", mime="text/plain",
        purpose="knowledge_source", uploaded_by="kb",
    )  # fmt: skip
    await svc.files.client(service="scanner", scopes=["files:decide"]).report_scan(
        svc.tenant, kb.file.id, status="clean", engine="clamav"
    )
    own = await svc.stored(b"Levy notice for account 4471.")
    unticked_knowledge(svc)
    c = svc.client
    asked = await c.post("/v1/documents/readings", json={"fileId": kb.file.id})
    read = await c.get(f"/v1/documents/readings/{kb.file.id}")
    assert [asked.status_code, read.status_code] == [403, 403], (asked.text[:200], read.text[:200])
    mine = await c.post("/v1/documents/readings", json={"fileId": own})
    assert mine.status_code in (200, 202), mine.text[:200]
