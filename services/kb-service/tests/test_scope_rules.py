"""A base's scope is judged twice: in SQL by a search (`scope.in_scope`) and in Python by the pages
(`retrieval.Scope.reads`). One table of cases, both rules: they must read the same documents."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.retrieval import Scope, Search
from ops_kb.store import KnowledgeStore
from ops_kb.store.knowledge import kb_chunks, kb_items
from ops_kb.store.scope import FOUND, in_scope
from ops_store import isolation

from .test_list_routes import base_row, insert_rows, item_row, source_row

ODD_NAME = """cost "centre" v1.2's"""
LONG = "x" * 5000
# Each document is one source with its collection and tags, and one piece with its metadata.
DOCUMENTS: dict[str, tuple[str, list[str], dict[str, Any]]] = {
    "plain": ("Policies", [], {}),
    "tagged": ("Policies", ["uk"], {"region": "uk", "since": "2026-01-02", "grade": "apple"}),
    "other": ("Rates", ["uk", "draft"], {"region": "", "since": "2025-12-31", "grade": "Banana"}),
    "typed": ("Rates", ["us"], {"region": None, "since": 7, "grade": "éclair"}),
    # What a database may read as equal, cut short or refuse: letter case, a trailing space, a field name that is no
    # plain word, text over 4,000 characters, a list, and a character outside the basic plane.
    "cased": ("rates", ["UK"], {"region": "UK", "grade": "\U0001f600"}),
    "spaced": ("Rates ", ["uk "], {"region": "uk ", ODD_NAME: "yes"}),
    "long": ("Policies", ["it's"], {"region": LONG}),
    # Two fields whose names differ by a trailing space only: each is read as itself.
    "twinned": ("Policies", ["uk"], {"region": "draft", "region ": "uk"}),
    "listed": ("Policies", ["uk", "us"], {"region": ["uk"]}),
}


def conditions(*each: tuple[str, str, str], match: str = "all") -> Scope:
    return Scope(conditions=each, match=match)


# More values than SQL Server takes parameters in a statement.
MANY = tuple(f"none{n}" for n in range(3000))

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
    "a collection with a trailing space": Scope(collections=("Rates ",)),
    "a tag in capitals": Scope(tags_include=("UK",), include_untagged=False),
    "tags with a space or a quote": Scope(tags_include=("uk ", "it's"), include_untagged=False),
    "a tag left out, not its other spellings": Scope(tags_exclude=("uk",)),
    "is, with a trailing space": conditions(("region", "is", "uk ")),
    "is not, with a trailing space": conditions(("region", "is_not", "uk ")),
    "a field name that is no plain word": conditions((ODD_NAME, "is", "yes")),
    "such a field left empty": conditions((ODD_NAME, "is_not", "yes")),
    "a field name with a trailing space": conditions(("region ", "is", "uk")),
    "is long": conditions(("region", "is", LONG)),
    "thousands of collections": Scope(collections=("Rates ", *MANY)),
    "thousands of tags kept": Scope(tags_include=("UK", *MANY), include_untagged=False),
    "thousands of tags left out": Scope(tags_exclude=("uk ", *MANY)),
    "one of thousands": conditions(("region", "one_of", ",".join(("UK", *MANY)))),
    "after, past the basic plane": conditions(("grade", "after", "\uf900")),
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

    link, _, i, _ = FOUND
    differs: dict[str, tuple[list[str], list[str]]] = {}
    for label, scope in CASES.items():
        query = sa.select(i.c.title).where(
            i.c.tenant_id == tenant, FOUND.joined(), in_scope([base["id"]], Search(scopes={base["id"]: scope}))
        )
        with isolation.scope(tenant, "team_ops"):
            async with store.tx() as c:
                searched = sorted((await c.execute(query)).scalars())
        paged = sorted(
            name
            for name, (collection, tags, metadata) in DOCUMENTS.items()
            if scope.reads(sources[name]["id"], collection, tags, [metadata], outdated=False)
        )
        if searched != paged:
            differs[label] = (searched, paged)
    assert differs == {}, "(search, pages) per case"

    named = Scope(source_ids=(sources["plain"]["id"],))
    both = sa.select(i.c.title, link.c.kb_id).where(
        i.c.tenant_id == tenant,
        FOUND.joined(),
        in_scope([base["id"], other["id"]], Search(scopes={base["id"]: named, other["id"]: Scope()})),
    )
    with isolation.scope(tenant, "team_ops"):
        async with store.tx() as c:
            read = sorted((str(title), str(kb)) for title, kb in await c.execute(both))
    assert read == sorted([("plain", base["id"]), *((name, other["id"]) for name in DOCUMENTS)])
    assert [n for n in DOCUMENTS if named.reads(sources[n]["id"], "Policies", [], [], outdated=False)] == ["plain"]
