"""An approval that is only partly carried out, by failure mode: a bulk one that stops at a change already decided, or
decides or refreshes twice when sent again; a held version approved while its reading cannot be used or its document is
deleted; approved pairs that leave search with the text they came from; and one never marked for a second look."""

from __future__ import annotations

import asyncio
import contextvars
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import FilesServiceIntake
from ops_kb.store.knowledge import KnowledgeStore

from .conftest import kb_client, sync_run
from .files_fake import FakeFilesService
from .pdfs import policy_pdf
from .readings_fake import LocalReadings
from .test_bases_and_sources import data
from .test_changed_document_keeps_answering import _held_rate_change  # pyright: ignore[reportPrivateUsage]
from .test_faq_drafts import SECTIONS, drafted, queue, search
from .test_faq_drafts import ai as ai  # noqa: PLC0414 - the fixture
from .test_faq_drafts import client as client  # noqa: PLC0414 - the fixture
from .test_sync import upload
from .test_unusable_reading import Newer

DECIDE = "/v1/knowledge-changes/decide"


async def decide(client: httpx.AsyncClient, ids: list[str], decision: str) -> int:
    """The answer's status; an error the service did not answer is its 500."""
    try:
        return (await client.post(DECIDE, json={"ids": ids, "decision": decision})).status_code
    except Exception:
        return 500


async def status_of(client: httpx.AsyncClient, change_id: str) -> str:
    return data(await client.get(f"/v1/knowledge-changes/{change_id}"))["status"]


@pytest.mark.parametrize("other", ["decided before the call", "decided during the call"])
async def test_a_pair_approved_beside_one_already_decided_is_searchable(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    """Two pairs approved in one call, the second rejected by another decision before the call or part-way through it:
    the rejection stands, the first pair, once it reads approved, is found by search, and the answer names both."""
    _, kb = await drafted(client)
    waiting = {d["faq"]["question"]: d["id"] for d in await queue(client)}
    recall, cutoff = waiting["glimmerword what about recalls?"], waiting["glimmerword what about cut-off?"]
    plain, rejected = KnowledgeStore.update_change, list[int]()

    async def update_change(self: KnowledgeStore, tenant_id: str, change_id: str, values: Any) -> Any:
        if not rejected and change_id == recall:
            rejected.append(0)
            # Another caller's request: its own context, so it shares no transaction with the approval.
            other_call = asyncio.create_task(decide(client, [cutoff], "reject"), context=contextvars.Context())
            rejected[0] = await other_call
        return await plain(self, tenant_id, change_id, values)

    if other == "decided before the call":
        rejected.append(await decide(client, [cutoff], "reject"))
    else:
        monkeypatch.setattr(KnowledgeStore, "update_change", update_change)
    answer = await client.post(DECIDE, json={"ids": [recall, cutoff], "decision": "approve"})
    monkeypatch.undo()
    statuses = (await status_of(client, recall), await status_of(client, cutoff))
    assert (rejected, statuses) == ([200], ("approved", "rejected")), (rejected, statuses)
    found = [p["section"] for p in await search(client, kb["id"], "glimmerword recalls") if p["matched"] == "faq"]
    assert [s.split(" > ")[-1] for s in found] == ["Recalls"], f"sections the approved pair is found in: {found}"
    error = answer.json()["error"]
    assert (answer.status_code, error["code"]) == (409, "some_not_decided"), answer.text
    [refused] = error["details"]["refused"]
    assert error["details"]["decided"] == [recall], error
    assert (refused["id"], refused["code"], bool(refused["message"])) == (cutoff, "draft_decided", True), error


async def test_a_decision_sent_again_writes_nothing_and_leaves_the_first_as_it_was(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bulk approval that refused one of two pairs is sent again by another person, whole and then with the approved
    pair alone: the pair counts as decided both times, who approved it, when and why stay the first's, and no pair is
    made searchable a second time."""
    await drafted(client)
    recall, cutoff = [d["id"] for d in sorted(await queue(client), key=lambda d: d["faq"]["question"], reverse=True)]
    assert await decide(client, [cutoff], "reject") == 200
    both = {"ids": [recall, cutoff], "decision": "approve"}
    assert (await client.post(DECIDE, json={**both, "reason": "Checked."})).status_code == 409
    first = data(await client.get(f"/v1/knowledge-changes/{recall}"))
    assert (first["status"], first["decisionReason"]) == ("approved", "Checked."), first
    plain, refreshed = KnowledgeStore.replace_faq_units, list[str]()

    async def replace_faq_units(self: KnowledgeStore, tenant_id: str, item_id: str, units: Any) -> None:
        refreshed.append(item_id)
        await plain(self, tenant_id, item_id, units)

    monkeypatch.setattr(KnowledgeStore, "replace_faq_units", replace_faq_units)
    async with kb_client(engine, tenant, "vera@harborpine.example") as vera:
        again = await vera.post(DECIDE, json={**both, "reason": "Again."})
        alone = await vera.post(DECIDE, json={"ids": [recall], "decision": "approve", "reason": "Again."})
    assert (again.status_code, alone.status_code) == (409, 200), (again.text, alone.text)
    assert again.json()["error"]["details"]["decided"] == [recall], again.text
    assert data(await client.get(f"/v1/knowledge-changes/{recall}")) == first
    assert refreshed == [], f"documents whose pairs were written again: {refreshed}"


class _NewerWhenLookedAt(Newer):
    """documents-service whose kept readings, too, have a page field this build does not have, while `newer`."""

    newer = False

    async def reading_now(
        self, tenant: str, team: str, file_id: str, *, ocr: str, pictures: str | None = None
    ) -> dict[str, Any]:
        answer = await super().reading_now(tenant, team, file_id, ocr=ocr, pictures=pictures)
        if not self.newer or "pages" not in answer:
            return answer
        return {**answer, "pages": [{**p, "unheard": 1} for p in answer["pages"]]}


async def test_a_held_version_approved_while_its_reading_cannot_be_parsed_is_answered_as_approved(
    engine: AsyncEngine, tenant: str
) -> None:
    """The held version's stored reading cannot be parsed when the change is approved: the approval is answered and
    stays saved, and by the next sync the file's reading is asked for again or the document says why it failed."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    readings = _NewerWhenLookedAt(intake)
    async with kb_client(engine, tenant, files=intake, readings=readings) as client:
        _, src, held, approved_file = await _held_rate_change(client, fake, files, tenant)
        readings.newer = True
        readings.asks.clear()
        answered = await decide(client, [held["id"]], "approve")
        seen = (answered, await status_of(client, held["id"]))
        await sync_run(client, src["id"])
        [item] = data(await client.get(f"/v1/sources/{src['id']}/items"))["data"]
    assert seen == (200, "approved"), f"the approval's answer, then the change's status: {seen}"
    failed = item["status"] == "failed" and bool(item.get("error"))
    assert approved_file in readings.asks or failed, (readings.asks, item)


async def test_a_held_version_approved_as_its_source_is_deleted_is_answered_as_approved(
    engine: AsyncEngine, tenant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The source is deleted once the approval of a held version is saved and its file's reading is looked at: the
    approval is answered as approved, and reads so afterwards."""
    fake = FakeFilesService()
    files = fake.client()
    intake = FilesServiceIntake(files)
    plain, deleted = LocalReadings.reading_now, list[int]()
    async with kb_client(engine, tenant, files=intake, readings=LocalReadings(intake)) as client:
        _, src, held, _ = await _held_rate_change(client, fake, files, tenant)

        async def delete() -> int:
            return (await client.delete(f"/v1/sources/{src['id']}")).status_code

        async def reading_now(self: LocalReadings, *a: Any, **k: Any) -> Any:
            if not deleted:
                deleted.append(0)
                # Another caller's request: its own context, so it shares no transaction with the approval.
                deleted[0] = await asyncio.create_task(delete(), context=contextvars.Context())
            return await plain(self, *a, **k)

        monkeypatch.setattr(LocalReadings, "reading_now", reading_now)
        answer = await client.post(DECIDE, json={"ids": [held["id"]], "decision": "approve"})
        status = await status_of(client, held["id"])
    assert (deleted, status) == ([204], "approved"), (deleted, status)
    assert [c["status"] for c in data(answer)] == ["approved"], answer.text


async def test_approved_pairs_are_settled_when_a_held_version_of_their_document_is_approved(
    client: httpx.AsyncClient,
) -> None:
    """A held version changes both sections two approved pairs came from and keeps the sentence one of them quotes. Once
    it is approved both pairs are due a second look, the one still quoted is found by search and the other is not, and
    the pairs drafted from the new text wait for review."""
    src, kb = await drafted(client)
    data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json={"sync": {"changes": "review"}}))
    pairs = {d["faq"]["question"]: d["id"] for d in await queue(client)}
    assert await decide(client, list(pairs.values()), "approve") == 200
    changed = [
        ("Recalls", "A recall is asked of the receiving bank. It can take five business days to come back."),
        ("Cut-off", "Wires sent after five in the afternoon leave on the next business day."),
    ]
    await upload(client, src["id"], "wires.pdf", policy_pdf("Wire handbook", changed))
    counts = (await sync_run(client, src["id"]))["counts"]
    [held] = await queue(client)
    assert (counts.get("waiting"), counts["unchanged"], counts["upserted"]) == (1, 0, 0), counts
    assert held.get("faq") is None and await decide(client, [held["id"]], "approve") == 200, held
    statuses = [await status_of(client, i) for i in pairs.values()]
    hits = await search(client, kb["id"], "glimmerword recalls cut-off")
    found = [p["section"].split(" > ")[-1] for p in hits if p["matched"] == "faq"]
    waiting = sorted(d["faq"]["answer"] for d in await queue(client) if d["status"] == "pending")
    want = (["source_changed"] * 2, ["Recalls"], [changed[0][1].split(". ")[0] + ".", changed[1][1]])
    assert (statuses, found, waiting) == want, (
        f"statuses, sections found, answers waiting: {(statuses, found, waiting)}"
    )


async def test_a_pair_approved_as_a_sync_replaces_its_section_is_marked_by_the_next_sync(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sync that found a section changed marks its waiting draft as replaced, and the draft is approved just before
    that write: the approval stands, and by the end of the next sync the pair is due a second look."""
    src, _ = await drafted(client)
    recall = next(d["id"] for d in await queue(client) if "recalls" in d["faq"]["question"])
    changed = [("Recalls", "A recall is asked of the sending bank. It can take five business days."), SECTIONS[1]]
    await upload(client, src["id"], "wires.pdf", policy_pdf("Wire handbook", changed))
    plain, approved = KnowledgeStore.update_change, list[int]()

    async def update_change(self: KnowledgeStore, tenant_id: str, change_id: str, values: Any) -> Any:
        if not approved and change_id == recall and values.get("status") == "superseded":
            approved.append(0)
            # Another caller's request: its own context, so it shares no transaction with the sync.
            approval = asyncio.create_task(decide(client, [recall], "approve"), context=contextvars.Context())
            approved[0] = await approval
        return await plain(self, tenant_id, change_id, values)

    monkeypatch.setattr(KnowledgeStore, "update_change", update_change)
    await sync_run(client, src["id"])
    monkeypatch.undo()
    assert approved == [200], approved
    await sync_run(client, src["id"])
    status = await status_of(client, recall)
    assert status == "source_changed", f"the approved pair's status after the next sync: {status}"


async def test_a_held_version_approved_as_its_document_is_deleted_adds_no_pairs_and_is_answered_as_approved(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The document is deleted once the approval of its held version is saved, before the pairs drafted from the new
    text are added: the approval is answered as approved, and no pair waits for a document that is gone."""
    src, kb = await drafted(client)
    data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json={"sync": {"changes": "review"}}))
    changed = [("Recalls", "A recall is asked of the receiving bank within five days."), SECTIONS[1]]
    await upload(client, src["id"], "wires.pdf", policy_pdf("Wire handbook", changed))
    await sync_run(client, src["id"])
    held = next(d for d in await queue(client) if d.get("faq") is None)
    plain, deleted = KnowledgeStore.add_drafts, list[int]()

    async def add_drafts(self: KnowledgeStore, *a: Any, **k: Any) -> None:
        if not deleted:
            deleted.append(0)
            # Another caller's request: its own context, so it shares no transaction with the approval.
            delete = asyncio.create_task(
                asyncio.wait_for(client.delete(f"/v1/items/{held['documentId']}"), 30), context=contextvars.Context()
            )
            deleted[0] = (await delete).status_code
        await plain(self, *a, **k)

    monkeypatch.setattr(KnowledgeStore, "add_drafts", add_drafts)
    answered = await decide(client, [held["id"]], "approve")
    monkeypatch.undo()
    seen = (deleted, answered, await status_of(client, held["id"]), await queue(client))
    assert seen == ([204], 200, "approved", []), seen
