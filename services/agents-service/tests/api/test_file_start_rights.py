"""Starting runs from a file a person may not read, by failure mode: agents-service reads the file with its own service
token, so a person whom knowledge search refuses reads a knowledge base's file by naming its id as a batch's CSV or a
test email's attachment; and the check that closes it must still start from a file of their own."""

from __future__ import annotations

from tests.api.test_batches import WID, csv, ready, wired
from tests.api.test_chat_attachment_rights import NO_SEARCH
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.api.test_workflow_start_kind import WORKFLOWS
from tests.engine.test_lifecycle_rights import BUILDER


async def test_a_person_refused_knowledge_search_starts_no_batch_from_a_knowledge_file(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    _, files = wired(c)
    kb_file = await ready(c, files, csv(3))
    files.stored[kb_file]["purpose"] = "knowledge_source"
    own = await ready(c, files, csv(3))
    body = {"mode": "live", "dryRun": True}
    res = await c.post(f"/v1/workflows/{WID}/batches", json={**body, "fileId": kb_file}, headers=NO_SEARCH)
    assert res.status_code == 403, res.text[:300]
    res = await c.post(f"/v1/workflows/{WID}/batches", json={**body, "fileId": own}, headers=NO_SEARCH)
    assert res.status_code == 200 and res.json()["data"]["rows"] == 3, res.text[:300]


async def test_a_person_refused_knowledge_search_attaches_no_knowledge_file_to_a_test_email(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    _, files = wired(c)
    made = await c.post("/v1/workflows/definitions", json={"definition": WORKFLOWS["by_email"]}, headers=BUILDER)
    assert made.status_code == 201, made.text
    kb_file = await ready(c, files, b"%PDF-1.7 board minutes", name="board-minutes.pdf")
    files.stored[kb_file]["purpose"] = "knowledge_source"
    own = await ready(c, files, b"%PDF-1.7 levy notice", name="levy_notice.pdf")

    def sent(fid: str) -> dict[str, object]:
        values = {
            "from": "court@county.example",
            "subject": "Levy",
            "body": "Attached.",
            "attachments": [{"fileId": fid}],
        }
        return {"workflowId": "by_email", "mode": "test", "values": values}

    res = await c.post("/v1/runs/start", json=sent(kb_file), headers=NO_SEARCH)
    assert res.status_code == 403, res.text[:300]
    res = await c.post("/v1/runs/start", json=sent(own), headers=NO_SEARCH)
    assert res.status_code == 202, res.text[:300]
