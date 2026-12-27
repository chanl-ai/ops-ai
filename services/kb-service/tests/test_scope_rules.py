"""A base's scope is judged twice: in SQL by a search (`fulltext.scope_sql`) and in Python by the pages
(`retrieval.Scope.reads`). One table of cases, both rules: they must read the same documents."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.retrieval import Scope, Search
from ops_kb.store import KnowledgeStore
from ops_kb.store.fulltext import scope_sql
from ops_kb.store.knowledge import kb_chunks, kb_items
from ops_store import isolation

from .test_list_routes import base_row, insert_rows, item_row, source_row

# Each document is one source with its collection and tags, and one piece with its metadata.
DOCUMENTS: dict[str, tuple[str, list[str], dict[str, Any]]] = {
    "plain": ("Policies", [], {}),
    "tagged": ("Policies", ["uk"], {"region": "uk", "since": "2026-01-02", "grade": "apple"}),
    "other": ("Rates", ["uk", "draft"], {"region": "", "since": "2025-12-31", "grade": "Banana"}),
    "typed": ("Rates", ["us"], {"region": None, "since": 7, "grade": "éclair"}),
}


def conditions(*each: tuple[str, str, str], match: str = "all") -> Scope:
    return Scope(conditions=each, match=match)


CASES: dict[str, Scope] = {
    "everything": Scope(),
    "a collection": Scope(collections=("Rates",)),
    "a tag kept": Scope(tags_include=("uk",)),
    "a tag kept, untagged dropped": Scope(tags_include=("uk",), include_untagged=False),
    "a tag left out": Scope(tags_exclude=("draft",)),
    "untagged dropped": Scope(include_untagged=False),
    "exists": conditions(("region", "exists", "")),
    "is": conditions(("region", "is", "uk")),
    "is empty": conditions(("region", "is", "")),
    "is not": conditions(("region", "is_not", "uk")),
    "is not empty": conditions(("region", "is_not", "")),
    "one of": conditions(("region", "one_of", "uk, us")),
    "one of nothing": conditions(("region", "one_of", "")),
    "one of only commas": conditions(("region", "one_of", " , ")),
    "a number as text": conditions(("since", "is", "7")),
    "before a date": conditions(("since", "before", "2026-01-01")),
    "after a date": conditions(("since", "after", "2026-01-01")),
    "before a word": conditions(("grade", "before", "apple")),
    "after a word": conditions(("grade", "after", "apple")),
    "all of two": conditions(("region", "is", "uk"), ("grade", "is", "apple")),
    "any of two": conditions(("region", "is", "uk"), ("grade", "is", "Banana"), match="any"),
}


async def test_search_and_pages_read_the_same_documents_under_each_scope(engine: AsyncEngine, tenant: str) -> None:
    store = KnowledgeStore(engine)
    base = base_row(tenant, "team_ops", "Claims")
    sources = {name: source_row(tenant, "team_ops", name) for name in DOCUMENTS}
    for name, (collection, tags, _) in DOCUMENTS.items():
        sources[name]["collection"], sources[name]["tags"] = collection, tags
    with isolation.scope(tenant, "team_ops"):
        for row in sources.values():
            await store.create_source(row, [])
        await store.create_base(base, [s["id"] for s in sources.values()])
    for name, (_, _, metadata) in DOCUMENTS.items():
        item = item_row(sources[name]["id"], name) | {"chunk_count": 1}
        await insert_rows(engine, tenant, "team_ops", kb_items, item)
        piece = {"id": f"chk_{name}", "item_id": item["id"], "metadata": metadata, "version": 1, "position": 0}
        await insert_rows(
            engine, tenant, "team_ops", kb_chunks, piece | {"title": name, "section": "", "tokens": 1, "text": name}
        )
    # A second base reads every source with no scope: it must add nothing to the first one's.
    other = base_row(tenant, "team_ops", "Quotes")
    with isolation.scope(tenant, "team_ops"):
        await store.create_base(other, [s["id"] for s in sources.values()])

    differs: dict[str, tuple[list[str], list[str]]] = {}
    for label, scope in CASES.items():
        clause, params = scope_sql([base["id"]], Search(scopes={base["id"]: scope}))
        query = sa.text(
            "SELECT i.title FROM kb_items i "  # noqa: S608
            "JOIN kb_base_sources l ON l.tenant_id = i.tenant_id AND l.source_id = i.source_id "
            "JOIN kb_sources s ON s.tenant_id = i.tenant_id AND s.id = i.source_id "
            "JOIN kb_chunks c ON c.tenant_id = i.tenant_id AND c.item_id = i.id "
            f"WHERE i.tenant_id = :tenant AND {clause}"
        )
        with isolation.scope(tenant, "team_ops"):
            async with store.tx() as c:
                searched = sorted((await c.execute(query, {"tenant": tenant, **params})).scalars())
        paged = sorted(
            name
            for name, (collection, tags, metadata) in DOCUMENTS.items()
            if scope.reads(sources[name]["id"], collection, tags, [metadata], outdated=False)
        )
        if searched != paged:
            differs[label] = (searched, paged)
    assert differs == {}, "(search, pages) per case"

    named = Scope(source_ids=(sources["plain"]["id"],))
    clause, params = scope_sql([base["id"], other["id"]], Search(scopes={base["id"]: named}))
    with isolation.scope(tenant, "team_ops"):
        async with store.tx() as c:
            both = await c.execute(
                sa.text(
                    "SELECT DISTINCT i.title, l.kb_id FROM kb_items i "  # noqa: S608
                    "JOIN kb_base_sources l ON l.tenant_id = i.tenant_id AND l.source_id = i.source_id "
                    "JOIN kb_sources s ON s.tenant_id = i.tenant_id AND s.id = i.source_id "
                    "JOIN kb_chunks c ON c.tenant_id = i.tenant_id AND c.item_id = i.id "
                    f"WHERE i.tenant_id = :tenant AND {clause}"
                ),
                {"tenant": tenant, **params},
            )
            read = sorted((str(title), str(kb)) for title, kb in both)
    assert read == sorted([("plain", base["id"]), *((name, other["id"]) for name in DOCUMENTS)])
    assert [n for n in DOCUMENTS if named.reads(sources[n]["id"], "Policies", [], [], outdated=False)] == ["plain"]
