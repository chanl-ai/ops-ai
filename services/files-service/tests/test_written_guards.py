# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Written items, a guard `test_written.py` does not reach: a service with nobody behind it writing one."""

from __future__ import annotations

from ops_identity import dev_service_signer
from ops_identity.testing import service_token
from tests import test_api
from tests.test_api import Client
from tests.test_written import WRITTEN, edit, memo, read, text

client = test_api.client


async def test_a_service_with_nobody_behind_it_writes_no_item(client: Client, tenant: str) -> None:
    token = service_token(
        dev_service_signer(),
        service="agents",
        audience="files",
        tenant_id=tenant,
        scopes=["files:create", "files:edit", "files:view"],
        team_id="team_ops",
    )
    service = {"Authorization": f"Bearer {token}"}
    async with client() as c:
        doc, seen, (cash, _, _) = await memo(c)
        refused = [
            await c.post(WRITTEN, json={"kind": "document", "title": "Letter"}, headers=service),
            await edit(
                c, doc, [{"op": "replace", "id": cash, "piece": text("Cash is 3%.")}], base=seen, headers=service
            ),
        ]
        assert (await read(c, doc))["revision"] == seen
    assert [r.status_code for r in refused] == [403, 403], [r.text[:120] for r in refused]
