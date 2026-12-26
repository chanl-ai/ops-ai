"""A knowledge base's settings, by failure mode: a save of one section that resets the others, a field the base no
longer keeps (or never had) saved as if it worked, and a preset that leaves a section unset or outlives a change."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.service import Who

from .test_bases_and_sources import data

SECTIONS = ("retrieval", "answer", "sync", "access", "sourceDefaults")


async def base(client: httpx.AsyncClient, **extra: Any) -> dict[str, Any]:
    body = {"name": "Card disputes", "owner": "maya@harborpine.example", **extra}
    return data(await client.post("/v1/knowledge-bases", json=body), 201)


async def test_a_patch_of_one_section_keeps_the_others(client: httpx.AsyncClient) -> None:
    kb = await base(client)
    patch = {
        "answer": {"shape": "chunks"},
        "sync": {"changes": "review", "staleAfterDays": 90},
        "access": {"mcp": {"enabled": True, "toolName": "search_disputes"}},
        "sourceDefaults": {"size": 300, "overlap": 30},
    }
    data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json=patch))
    data(await client.patch(f"/v1/knowledge-bases/{kb['id']}", json={"retrieval": {"chunkLimit": 4}}))
    got = data(await client.get(f"/v1/knowledge-bases/{kb['id']}"))
    assert got["retrieval"]["chunkLimit"] == 4 and got["retrieval"]["threshold"] == kb["retrieval"]["threshold"]
    assert got["answer"] == {**kb["answer"], "shape": "chunks"}
    assert got["sync"] == {**kb["sync"], "changes": "review", "staleAfterDays": 90}
    assert got["access"]["mcp"] == {"enabled": True, "toolName": "search_disputes"}
    assert got["access"]["members"] == {"mode": "all", "principals": []}
    assert got["sourceDefaults"] == {**kb["sourceDefaults"], "size": 300, "overlap": 30}
    assert got["automation"] == "suggest"


@pytest.mark.parametrize(
    "patch",
    [
        {"retrieval": {"model": "bank-standard"}},
        {"retrieval": {"citationStyle": "inline"}},
        {"answer": {"temperature": 0.2}},
        {"sync": {"everyHours": 6}},
        {"access": {"members": {"mode": "selected", "principals": ["usr_1"]}}},
        {"sourceDefaults": {"strategies": ["structure", "faq"]}},
    ],
)
async def test_an_unknown_or_dropped_field_is_refused(client: httpx.AsyncClient, patch: dict[str, Any]) -> None:
    kb = await base(client)
    r = await client.patch(f"/v1/knowledge-bases/{kb['id']}", json=patch)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_settings", r.text
    assert data(await client.get(f"/v1/knowledge-bases/{kb['id']}"))["retrieval"] == kb["retrieval"]


async def test_a_preset_fills_every_section_and_a_later_patch_wins(client: httpx.AsyncClient) -> None:
    raw = await base(client, name="Rate tables", preset="raw")
    precise = await base(client, name="Fee schedules", preset="precise")
    for kb in (raw, precise):
        assert all(kb[s] for s in SECTIONS), kb
        assert "answerShape" not in kb["retrieval"] and "model" not in kb["retrieval"]
    assert (raw["answer"]["shape"], precise["answer"]["shape"]) == ("chunks", "answer_with_citations")
    assert (raw["retrieval"]["chunkLimit"], precise["retrieval"]["chunkLimit"]) == (10, 5)
    assert precise["sourceDefaults"]["strategies"] == ["structure", "context_headers"]
    patched = data(
        await client.patch(
            f"/v1/knowledge-bases/{raw['id']}",
            json={"answer": {"shape": "answer_with_citations"}, "retrieval": {"chunkLimit": 3}},
        )
    )
    assert (patched["answer"]["shape"], patched["retrieval"]["chunkLimit"]) == ("answer_with_citations", 3)
    listed = {b["id"]: b for b in data(await client.get("/v1/knowledge-bases"))["data"]}
    assert listed[raw["id"]]["answer"]["shape"] == "answer_with_citations"


async def test_a_base_lists_the_details_its_sources_map_sorted_and_once(client: httpx.AsyncClient) -> None:
    """A filter on the base is built from these names; an empty list offers no detail to filter on though every
    passage carries them."""
    mapped, plain = await base(client, name="Fleet manuals"), await base(client, name="Depot notices")
    mappings = (
        [{"key": "region", "from": "static:north"}, {"key": "product_line", "from": "static:buses"}],
        [{"key": "region", "from": "field:area"}],
    )
    for n, mapping in enumerate(mappings):
        source = {"type": "push", "name": f"Manuals feed {n}", "kbIds": [mapped["id"]], "metadataMapping": mapping}
        data(await client.post("/v1/sources", json=source), 201)
    data(await client.post("/v1/sources", json={"type": "push", "name": "Notices feed", "kbIds": [plain["id"]]}), 201)
    assert data(await client.get(f"/v1/knowledge-bases/{mapped['id']}"))["metadataKeys"] == ["product_line", "region"]
    assert data(await client.get(f"/v1/knowledge-bases/{plain['id']}"))["metadataKeys"] == []


async def test_a_source_names_the_base_whose_sync_rule_is_in_force(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bases that share a source share one rule per document, the strictest. The source names the bases that set each
    rule in force, and says a base sets it, with no name, when that base is not one the caller may read."""
    src = data(await client.post("/v1/sources", json={"type": "push", "name": "Fees"}), 201)["id"]
    loose = await base(client, name="Branch help", sourceIds=[src])
    strict = await base(client, name="Policies", sourceIds=[src])
    rules = {"changes": "review", "removedAtSource": "keep", "staleAfterDays": 30}
    data(await client.patch(f"/v1/knowledge-bases/{strict['id']}", json={"sync": rules}))
    data(await client.patch(f"/v1/knowledge-bases/{loose['id']}", json={"sync": {"changes": "apply"}}))
    got = data(await client.get(f"/v1/sources/{src}"))["syncRules"]
    named = {"bases": [{"id": strict["id"], "name": "Policies"}], "setInAnotherBase": False}
    assert {k: got[k] for k in rules} == {k: {"value": v, **named} for k, v in rules.items()}, got
    assert [b["name"] for b in got["notifyOnFailure"]["bases"]] == ["Branch help", "Policies"], got

    def reads_none(_: Who, team_id: str | None) -> bool:
        return False

    monkeypatch.setattr(Who, "reads", reads_none)
    unseen = data(await client.get(f"/v1/sources/{src}"))["syncRules"]
    assert unseen["changes"] == {"value": "review", "bases": [], "setInAnotherBase": True}, unseen
    assert "Policies" not in str(unseen) and strict["id"] not in str(unseen), unseen


async def test_the_source_list_says_the_rule_in_force_at_no_query_per_source(
    client: httpx.AsyncClient, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list answered fixed values for what a sync does with removed documents, when they are stale and whether a
    failure is told, whatever the source's bases say."""
    strict = await base(client, name="Policies")
    rules = {"changes": "review", "removedAtSource": "keep", "staleAfterDays": 30, "notifyOnFailure": False}
    data(await client.patch(f"/v1/knowledge-bases/{strict['id']}", json={"sync": rules}))

    async def add(n: int) -> dict[str, Any]:
        made = {"type": "push", "name": f"Fees {n}", "kbIds": [strict["id"]]}
        return data(await client.post("/v1/sources", json=made), 201)

    asked: list[str] = []

    def seen(_c: Any, _cursor: Any, sql: str, *_: Any) -> None:
        asked.append(sql)

    async def listed() -> tuple[list[dict[str, Any]], int]:
        asked.clear()
        rows = data(await client.get("/v1/sources", params={"pageSize": 50}))["data"]
        return rows, len(asked)

    await add(0)
    event.listen(engine.sync_engine, "before_cursor_execute", seen)
    one, for_one = await listed()
    for n in range(1, 20):
        await add(n)
    rows, for_twenty = await listed()
    assert (len(one), len(rows)) == (1, 20) and for_twenty == for_one > 0, (for_one, for_twenty)
    shown = [(r["deletedAtSource"], r["staleAfterDays"], r["notifyOnFailure"]) for r in rows]
    assert set(shown) == {("keep", 30, False)}, shown
    detail = data(await client.get(f"/v1/sources/{rows[0]['id']}"))
    assert rows[0]["syncRules"] == detail["syncRules"], rows[0]
    assert rows[0]["syncRules"]["staleAfterDays"]["bases"] == [{"id": strict["id"], "name": "Policies"}], rows[0]

    def reads_none(_: Who, team_id: str | None) -> bool:
        return False

    monkeypatch.setattr(Who, "reads", reads_none)
    [unseen, *_], _ = await listed()
    assert unseen["syncRules"]["changes"] == {"value": "review", "bases": [], "setInAnotherBase": True}, unseen
