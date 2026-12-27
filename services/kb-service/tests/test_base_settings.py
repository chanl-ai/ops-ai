"""A knowledge base's settings, by failure mode: a save of one section that resets the others, a field the base no
longer keeps (or never had) saved as if it worked, and a preset that leaves a section unset or outlives a change."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from .test_bases_and_sources import data
from .test_ownership import _signed_in  # pyright: ignore[reportPrivateUsage]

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
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    """Bases that share a source share one rule per document, the strictest. The source names the bases that set each
    rule in force."""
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


async def test_the_source_list_says_the_rule_in_force_at_no_query_per_source(
    client: httpx.AsyncClient, engine: AsyncEngine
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


async def test_every_reply_that_shows_a_source_says_the_rule_in_force(client: httpx.AsyncClient) -> None:
    strict = await base(client, name="Policies")
    rules = {"removedAtSource": "keep", "staleAfterDays": 30, "notifyOnFailure": False}
    data(await client.patch(f"/v1/knowledge-bases/{strict['id']}", json={"sync": rules}))
    made = data(await client.post("/v1/sources", json={"type": "push", "name": "Fees", "kbIds": [strict["id"]]}), 201)
    one = f"/v1/sources/{made['id']}"
    replies = {
        "create": made,
        "save": data(await client.patch(one, json={"tags": ["fees"]})),
        "pause": data(await client.post(f"{one}/pause")),
        "base": data(await client.get(f"/v1/knowledge-bases/{strict['id']}"))["attached"][0]["source"],
    }
    shown = {k: (r["deletedAtSource"], r["staleAfterDays"], r["notifyOnFailure"]) for k, r in replies.items()}
    assert shown == dict.fromkeys(replies, ("keep", 30, False)), shown


async def test_a_sources_rules_say_nothing_of_a_base_the_person_may_not_read(
    client: httpx.AsyncClient, engine: AsyncEngine, tenant: str
) -> None:
    """The person's own team's base sets the rules in force. A base of another team linked to the source has stricter
    ones: neither its name nor its id is told, by the source or by the list of sources. A person of the same team
    who may not read knowledge is refused the source itself (test_content_reads)."""
    src = data(await client.post("/v1/sources", json={"type": "push", "name": "Fees"}), 201)["id"]
    mine = await base(client, name="Policies", sourceIds=[src])
    body = {"name": "Fraud rules", "owner": "maya@harborpine.example"}
    fraud = {"X-Team-Id": "team_fraud"}
    theirs = data(await client.post("/v1/knowledge-bases", json=body, headers=fraud), 201)["id"]
    stricter = {"sync": {"changes": "review", "staleAfterDays": 7}}
    data(await client.patch(f"/v1/knowledge-bases/{theirs}", json=stricter, headers=fraud))
    # Written as from before such a link was refused.
    link = "INSERT INTO kb_base_sources (tenant_id, team_id, kb_id, source_id) VALUES (:t, 'team_fraud', :k, :s)"
    async with engine.begin() as c:
        await c.execute(sa.text(link), {"t": tenant, "k": theirs, "s": src})
    async with _signed_in(engine, tenant, "ravi@harborpine.example", "team_ops", {"team_ops": "builder"}) as ravi:
        opened = data(await ravi.get(f"/v1/sources/{src}"))
        [row] = data(await ravi.get("/v1/sources"))["data"]
    for seen in (opened, row):
        assert seen["syncRules"]["changes"]["bases"] == [{"id": mine["id"], "name": "Policies"}], seen["syncRules"]
        assert "Fraud rules" not in str(seen) and theirs not in str(seen), seen
