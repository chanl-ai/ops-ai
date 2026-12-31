"""A source's trust, by failure mode: a trusted document that answers standing behind a better scored one, a trusted
document that does not answer standing ahead of one that does, a changed trust waiting for a rebuild, a rule that does
not reach a web page by its address or a file by its folder, a rule that matches nothing being saved, and an answer
model not told which passages to follow, or told when every source is as trusted as the next."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.files import KnowledgeFiles
from ops_kb.query_steps import ModelsQuery
from ops_kb.trust import ItemPlace, Trust, level_of
from ops_service_kit.model_calls import ModelCalls

from .conftest import kb_client
from .test_bases_and_sources import data
from .test_query_answer import ScriptedChat
from .test_rerank_and_rewrite import FakeQuery, base_with_pages, query
from .test_search_filters import pushed


async def source_of(client: httpx.AsyncClient, item: dict[str, object]) -> str:
    return str(data(await client.get(f"/v1/items/{item['id']}"))["sourceId"])


async def test_trust_orders_only_what_answers_and_needs_no_rebuild(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    fake = FakeQuery({"14 days": 9, "30 days": 7, "greenhouse": 3})
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=fake) as client:
        kb = data(await client.post("/v1/knowledge-bases", json={"name": "Shop", "owner": "j@x.com"}), 201)["id"]
        blog = await pushed(client, [kb], "Garden blog", "A plant order may be returned within 14 days.")
        policy = await pushed(client, [kb], "Returns policy", "A plant order may be returned within 30 days.")
        await pushed(client, [kb], "Care guide", "Keep a plant order in the greenhouse.", trust={"level": "high"})

        async def order() -> list[tuple[str, str | None]]:
            found = await query(client, kb, "return a plant order")
            return [(p["title"], p.get("trust")) for p in found["passages"]]

        assert await order() == [("Garden blog", None), ("Returns policy", None), ("Care guide", "high")]
        saved = data(
            await client.patch(f"/v1/sources/{await source_of(client, policy)}", json={"trust": {"level": "high"}})
        )
        assert saved["rebuild"] is None and saved["trust"] == {"level": "high", "rules": []}, saved
        assert await order() == [("Returns policy", "high"), ("Garden blog", None), ("Care guide", "high")]
        # A rule for one document, beside the source's own level.
        rule = {"field": "title", "value": "returns", "level": "low"}
        data(await client.patch(f"/v1/sources/{await source_of(client, policy)}", json={"trust": {"rules": [rule]}}))
        assert await order() == [("Garden blog", None), ("Returns policy", "low"), ("Care guide", "high")]
        empty = {"trust": {"rules": [{"field": "path", "value": " ", "level": "high"}]}}
        refused = await client.patch(f"/v1/sources/{await source_of(client, blog)}", json=empty)
        assert refused.status_code == 400 and "trust.rules.0.path" in refused.text, refused.text


@pytest.mark.parametrize(
    ("path", "title", "level"),
    [
        ("https://shop.example/help/returns", "Returns", "high"),
        ("help/returns.pdf", "Returns", "high"),
        ("https://shop.example/blog/2024/returns", "Returns", "low"),
        ("https://shop.example/about", "Draft: our story", "low"),
        ("https://shop.example/about", "Our story", "normal"),
    ],
)
def test_a_rule_reaches_a_page_by_address_a_file_by_folder_and_either_by_title(
    path: str, title: str, level: str
) -> None:
    rules = [("path", "/help/**", "high"), ("path", "blog/**", "low"), ("title", "draft", "low")]
    trust = Trust.model_validate({"rules": [{"field": f, "value": v, "level": to} for f, v, to in rules]})
    assert level_of(trust, ItemPlace(path, title)) == level


async def test_the_answer_model_is_told_whom_to_follow_only_when_trust_differs(
    engine: AsyncEngine, tenant: str, tmp_path: Path
) -> None:
    chat = ScriptedChat()
    http = httpx.AsyncClient(transport=httpx.MockTransport(chat.answer), base_url="http://models.test")
    model = ModelsQuery(ModelCalls(http, "kb-key"))
    async with kb_client(engine, tenant, files=KnowledgeFiles(tmp_path), query_model=model) as client:
        kb = await base_with_pages(client, {"rerank": False})
        item = await pushed(client, [kb], "Wire blog", "A domestic wire costs 20 dollars.")
        data(await client.patch(f"/v1/knowledge-bases/{kb}", json={"answer": {"shape": "answer_with_citations"}}))
        await query(client, kb, "domestic wire")
        source = await source_of(client, item)
        data(await client.patch(f"/v1/sources/{source}", json={"trust": {"level": "low"}}))
        found = await query(client, kb, "domestic wire")
    place = [p["title"] for p in found["passages"]].index("Wire blog") + 1
    before, after = (str(sent) for sent in chat.asked)
    assert "trusted passages:" not in before and f"Less trusted passages: [{place}]." in after, after
