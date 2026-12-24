"""A question nobody has asked for 90 days is dropped by the daily job; one asked since stays."""

from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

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
