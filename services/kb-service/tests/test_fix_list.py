"""A base's questions to fix, by failure mode: an unanswered question not listed or listed twice, one listed because the
embedding model could not be reached, personal data or the asker kept with it, another team reading it, a reader working
it, a solved one staying open, a reported answer landing on the wrong base, and a forged event writing a row.

The two events agents-service sends, as these tests read them (team and tenant from the service token):
`knowledge.answer.withheld` {kbIds, question}; `chat.answer.reported` {question, reason, cited: [{kbId, itemId}]}.
The agents service may not yet claim `events:emit` here (`Settings.service_scopes`), so its events answer 401."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import dev_service_signer
from ops_identity.testing import service_token

from .conftest import kb_client
from .test_bases_and_sources import data
from .test_doc_trust import FEES, TEAM, as_role, base_with, builder
from .test_ownership import _signed_in  # pyright: ignore[reportPrivateUsage]
from .vectors_fake import ConceptEmbedder

MISS = "Can I pay a mortgage in bitcoin?"


async def ask(client: httpx.AsyncClient, kb_id: str, question: str) -> None:
    got = data(await client.post("/v1/knowledge-bases/search", json={"kbIds": [kb_id], "question": question}))
    assert got["passages"] == [], got


async def listed(client: httpx.AsyncClient, kb_id: str, **params: Any) -> list[dict[str, Any]]:
    r = await client.get(f"/v1/knowledge-bases/{kb_id}/unanswered", params=params)
    return data(r)["data"]


async def event(
    client: httpx.AsyncClient, tenant: str, name: str, payload: dict[str, Any], team: str = TEAM
) -> httpx.Response:
    token = service_token(
        dev_service_signer(), service="agents", audience="kb", tenant_id=tenant,
        scopes=["events:emit"], team_id=team,
    )  # fmt: skip
    body = {"name": name, "key": f"evt_{name}_{team}", "teamId": team, "payload": payload}
    return await client.post("/v1/events", json=body, headers={"Authorization": f"Bearer {token}"})


async def test_the_same_question_asked_five_ways_is_one_row_counted_five_with_no_asker(
    engine: AsyncEngine, tenant: str
) -> None:
    async with builder(engine, tenant) as james:
        kb_id, _ = await base_with(james, ("Wire fees", FEES))
        for asked in (MISS, MISS.upper(), MISS.lower(), f"  {MISS}  ", MISS.rstrip("?")):
            await ask(james, kb_id, asked)
        [row] = await listed(james, kb_id)
    assert (row["count"], row["kind"], row["status"]) == (5, "unanswered", "open"), row
    assert "james" not in str(row).lower(), row


@pytest.mark.postgresql_only("asks the meaning lane, whose vector table SQL Server does not have")
async def test_a_question_the_search_could_not_finish_is_not_listed(engine: AsyncEngine, tenant: str) -> None:
    embedder = ConceptEmbedder()
    async with kb_client(engine, tenant, embedder=embedder) as james:
        kb_id, _ = await base_with(james, ("Wire fees", FEES))
        seen: dict[str, int] = {}
        for down in ("provider_unavailable", "alias_not_found"):
            embedder.down = down
            await ask(james, kb_id, MISS)
            seen[down] = len(await listed(james, kb_id))
    # An alias that names no model is how the stack is set up, so its searches are whole without it.
    assert seen == {"provider_unavailable": 0, "alias_not_found": 1}


async def test_an_email_in_a_question_is_stored_masked(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, _ = await base_with(james, ("Wire fees", FEES))
        await ask(james, kb_id, "Is kim.lee@example.com cleared for bitcoin mortgages?")
        [row] = await listed(james, kb_id)
    assert "[email]" in row["question"] and "kim.lee" not in str(row), row


async def test_another_team_cannot_read_a_bases_questions(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, _ = await base_with(james, ("Wire fees", FEES))
        await ask(james, kb_id, MISS)
        assert len(await listed(james, kb_id)) == 1
    async with _signed_in(engine, tenant, "ana@harborpine.example", "team_risk", {"team_risk": "builder"}) as ana:
        r = await ana.get(f"/v1/knowledge-bases/{kb_id}/unanswered")
        assert r.status_code == 404 and r.json()["error"]["code"] != "route_not_found", r.text


async def test_a_viewer_can_neither_read_the_list_nor_dismiss_from_it(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, _ = await base_with(james, ("Wire fees", FEES))
        await ask(james, kb_id, MISS)
        [row] = await listed(james, kb_id)
    async with as_role(engine, tenant, "viewer") as ravi:
        refused = [
            await ravi.get(f"/v1/knowledge-bases/{kb_id}/unanswered"),
            await ravi.patch(f"/v1/knowledge-unanswered/{row['id']}", json={"status": "discarded"}),
        ]
        assert [r.status_code for r in refused] == [403, 403], [r.text for r in refused]


async def test_a_solved_question_leaves_the_open_list_and_is_kept_under_solved(
    engine: AsyncEngine, tenant: str
) -> None:
    async with builder(engine, tenant) as james:
        kb_id, _ = await base_with(james, ("Wire fees", FEES))
        await ask(james, kb_id, MISS)
        [row] = await listed(james, kb_id)
        data(await james.patch(f"/v1/knowledge-unanswered/{row['id']}", json={"status": "solved"}))
        assert await listed(james, kb_id, status="open") == []
        assert [r["id"] for r in await listed(james, kb_id, status="solved")] == [row["id"]]


async def test_a_thumbs_down_is_listed_on_the_cited_base_only_with_its_reason_masked(
    engine: AsyncEngine, tenant: str
) -> None:
    async with builder(engine, tenant) as james:
        cited, ids = await base_with(james, ("Wire fees", FEES))
        searched_too, _ = await base_with(james, ("Card limits", "A debit card withdraws 500 a day."), name="Cards")
        payload = {
            "question": "What does a wire cost?",
            "reason": "Old fee, ask kim.lee@example.com",
            "cited": [{"kbId": cited, "itemId": ids["Wire fees"]}],
        }
        sent = await event(james, tenant, "chat.answer.reported", payload)
        assert sent.status_code == 202, sent.text
        [row] = await listed(james, cited)
        assert row["kind"] == "reported" and "[email]" in str(row["reasons"]) and "kim.lee" not in str(row), row
        assert await listed(james, searched_too) == []


async def test_a_withheld_answer_is_listed_once_however_often_the_event_arrives(
    engine: AsyncEngine, tenant: str
) -> None:
    async with builder(engine, tenant) as james:
        kb_id, _ = await base_with(james, ("Wire fees", FEES))
        for _ in range(2):
            sent = await event(james, tenant, "knowledge.answer.withheld", {"kbIds": [kb_id], "question": MISS})
            assert sent.status_code == 202, sent.text
        [row] = await listed(james, kb_id)
    assert row["count"] == 1, row


async def test_a_service_of_another_team_cannot_write_to_a_bases_list(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, _ = await base_with(james, ("Wire fees", FEES))
        forged = await event(
            james, tenant, "knowledge.answer.withheld", {"kbIds": [kb_id], "question": MISS}, team="team_risk"
        )
        gone, _ = await base_with(james, ("Card limits", "A debit card withdraws 500 a day."), name="Cards")
        assert (await james.delete(f"/v1/knowledge-bases/{gone}")).status_code == 204
        late = await event(james, tenant, "knowledge.answer.withheld", {"kbIds": [gone], "question": MISS})
        # Accepted and ignored: a refusal would have the sender deliver it again for ever.
        assert [forged.status_code, late.status_code] == [202, 202], (forged.text, late.text)
        assert await listed(james, kb_id) == []
