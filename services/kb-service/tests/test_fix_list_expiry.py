"""A question nobody has asked for 90 days is dropped by the daily job; one asked since stays."""

from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import dev_service_signer, mint_service_token
from ops_identity.testing import TEST_TOKEN_TTL_S
from ops_kb.store import questions as rows
from ops_kb.store.knowledge import KnowledgeStore, kb_unanswered
from ops_store import isolation

from .test_doc_trust import FEES, TEAM, base_with, builder
from .test_fix_list import MISS, ask, event, listed


async def test_a_question_expires_90_days_after_it_was_last_asked(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, _ = await base_with(james, ("Wire fees", FEES))
        await ask(james, kb_id, MISS)
        await ask(james, kb_id, "Do you sell boats?")
        with isolation.tenant_wide("test: age one question", tenant_id=tenant):
            async with engine.begin() as c:
                old = sa.and_(kb_unanswered.c.tenant_id == tenant, kb_unanswered.c.question == MISS)
                await c.execute(
                    sa.update(kb_unanswered).where(old).values(last_asked_at=datetime.now(UTC) - timedelta(days=91))
                )
        with isolation.scope(tenant, TEAM):
            await rows.expire(KnowledgeStore(engine), tenant, datetime.now(UTC) - timedelta(days=90))
        assert [r["question"] for r in await listed(james, kb_id)] == ["Do you sell boats?"]


async def test_a_report_naming_only_the_document_is_listed_on_its_base(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Wire fees", FEES))
        payload = {"question": MISS, "reason": "", "cited": [{"itemId": ids["Wire fees"]}]}
        sent = await event(james, tenant, "chat.answer.reported", payload)
        assert sent.status_code == 202, sent.text
        assert [r["kind"] for r in await listed(james, kb_id)] == ["reported"]


async def test_the_agents_service_may_send_nothing_but_its_reports(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        sent = await event(james, tenant, "reading.finished", {"fileId": "file_1"})
        assert sent.status_code == 403, sent.text


async def test_documents_service_may_not_report_an_answer(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, _ = await base_with(james, ("Wire fees", FEES))
        token = mint_service_token(
            dev_service_signer(), service="documents", audience="kb", tenant_id=tenant, ttl_s=TEST_TOKEN_TTL_S,
            scopes=["events:emit"], team_id=TEAM,
        )  # fmt: skip
        payload = {"kbIds": [kb_id], "question": MISS}
        body = {"name": "knowledge.answer.withheld", "key": "evt_docs", "teamId": TEAM, "payload": payload}
        sent = await james.post("/v1/events", json=body, headers={"Authorization": f"Bearer {token}"})
        assert sent.status_code == 403, sent.text
        assert await listed(james, kb_id) == []


async def test_an_entry_says_whether_it_was_a_search_miss_a_withheld_answer_or_a_thumbs_down(
    engine: AsyncEngine, tenant: str
) -> None:
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Wire fees", FEES))
        await ask(james, kb_id, "Do you sell boats?")
        await ask(james, kb_id, MISS)
        # The answer withheld for the search just counted: one asking, known as withheld.
        await event(james, tenant, "knowledge.answer.withheld", {"kbIds": [kb_id], "question": MISS})
        cited = [{"itemId": ids["Wire fees"]}]
        await event(james, tenant, "chat.answer.reported", {"question": "Old fee?", "reason": "", "cited": cited})
        found = {r["question"]: (r["origin"], r["count"]) for r in await listed(james, kb_id)}
        assert found == {"Do you sell boats?": ("search", 1), MISS: ("withheld", 1), "Old fee?": ("thumbs_down", 1)}


async def test_the_base_counts_the_documents_its_list_shows(engine: AsyncEngine, tenant: str) -> None:
    async with builder(engine, tenant) as james:
        kb_id, ids = await base_with(james, ("Wire fees", FEES), ("Card limits", "A card withdraws 500 a day."))
        retired = await james.put(f"/v1/items/{ids['Card limits']}/retired")
        assert retired.status_code == 200, retired.text
        base = (await james.get(f"/v1/knowledge-bases/{kb_id}")).json()["data"]
        rows_shown = (await james.get(f"/v1/knowledge-bases/{kb_id}/documents")).json()["data"]["data"]
        assert base["stats"]["documents"] == len(rows_shown) == 1
