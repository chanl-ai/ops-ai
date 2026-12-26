"""A definition applied on the version it was read at (`baseVersion`, `baseDigest` on POST /v1/workflows/definitions),
by failure mode: an apply made on an older version writes over the draft someone saved since; an apply made on the
newest version is refused; an apply naming no version stops saving, or does not say which version it came after; a
draft saved between the route's read and its write is written over; the same apply sent again is refused because of
the version it stored itself; an apply made on an older version passes because its definition was stored once before; a
builder of another team learns who saved a workflow that is not theirs."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_engine.store import DefinitionStore
from tests.engine.test_lifecycle import definition
from tests.engine.test_lifecycle_rights import (
    BUILDER,
    person,
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)

DEFINITIONS = "/v1/workflows/definitions"
WID = "ops_refunds"
# A second builder of the same team, and a builder of another team.
KIM = person("kim", "team_ops", "builder")
OTHER_TEAM = person("olu", "team_claims", "builder")

Stack = tuple[AsyncClient, AsyncEngine]


async def _apply(c: AsyncClient, who: dict[str, str], name: str, base: dict[str, Any] | None = None) -> Response:
    """`who` applies the workflow under `name`, made on `base` (a reply's or a read's `version` and `digest`)."""
    body: dict[str, Any] = {"definition": definition(WID) | {"name": name}}
    if base is not None:
        body |= {"baseVersion": base["version"], "baseDigest": base["digest"]}
    return await c.post(DEFINITIONS, json=body, headers=who)


async def _read(c: AsyncClient) -> dict[str, Any]:
    return (await c.get(f"{DEFINITIONS}/{WID}", headers=BUILDER)).json()["data"]


async def _one_then_kims_two(c: AsyncClient) -> dict[str, Any]:
    """Version 1 as its author's apply answered it, with a second builder's draft saved after it as version 2."""
    first = await _apply(c, BUILDER, "First")
    assert first.status_code == 201, first.text
    newer = await _apply(c, KIM, "Kim's draft")
    assert newer.status_code == 201 and newer.json()["data"]["version"] == 2, newer.text
    return first.json()["data"]


async def test_an_apply_made_on_an_older_version_is_refused_and_the_newer_draft_is_kept(
    stack: Stack,  # noqa: F811
) -> None:
    c, _ = stack
    read_at = await _one_then_kims_two(c)
    late = await _apply(c, BUILDER, "Made on version 1", read_at)
    assert late.status_code == 409, late.text
    error = late.json()["error"]
    kept = await _read(c)
    newest = kept["versions"][-1]
    assert error["code"] == "stale_base", error
    assert error["details"] == {"version": 2, "savedBy": newest["createdBy"], "savedAt": newest["createdAt"]}, error
    assert newest["createdBy"], newest
    assert [v["version"] for v in kept["versions"]] == [1, 2] and kept["definition"]["name"] == "Kim's draft", kept


async def test_an_apply_made_on_the_newest_version_is_saved(
    stack: Stack,  # noqa: F811
) -> None:
    c, _ = stack
    await _one_then_kims_two(c)
    # What `opsai workflows export` reads: the newest version and its digest.
    read = await _read(c)
    saved = await _apply(c, BUILDER, "Made on version 2", {"version": read["version"], "digest": read["digest"]})
    assert saved.status_code == 201, saved.text
    assert saved.json()["data"]["version"] == 3, saved.text
    assert (await _read(c))["definition"]["name"] == "Made on version 2"


async def test_an_apply_naming_no_version_is_saved_and_says_which_version_it_came_after(
    stack: Stack,  # noqa: F811
) -> None:
    c, _ = stack
    await _one_then_kims_two(c)
    saved = await _apply(c, BUILDER, "Names no version")
    assert saved.status_code == 201, saved.text
    made = saved.json()["data"]
    assert (made["version"], made.get("replacedVersion")) == (3, 2), made


async def test_the_same_apply_sent_again_on_its_first_base_answers_the_version_it_stored(
    stack: Stack,  # noqa: F811
) -> None:
    c, _ = stack
    read_at = (await _apply(c, BUILDER, "First")).json()["data"]
    stored = await _apply(c, BUILDER, "Second", read_at)
    assert stored.status_code == 201, stored.text
    again = await _apply(c, BUILDER, "Second", read_at)
    assert again.status_code == 200, again.text
    made, first = again.json()["data"], stored.json()["data"]
    assert (made["created"], made["version"], made["digest"]) == (False, 2, first["digest"]), made
    assert [v["version"] for v in (await _read(c))["versions"]] == [1, 2]


async def test_an_apply_of_an_older_versions_definition_on_an_old_base_is_refused(
    stack: Stack,  # noqa: F811
) -> None:
    """Only the newest version's definition may pass on an old base. Answering 200 for any stored definition would tell
    the caller their file is applied while the newest version is another person's."""
    c, _ = stack
    read_at = await _one_then_kims_two(c)
    late = await _apply(c, BUILDER, "First", read_at)
    assert late.status_code == 409, late.text
    error = late.json()["error"]
    assert (error["code"], error["details"]["version"]) == ("stale_base", 2), error
    kept = await _read(c)
    assert [v["version"] for v in kept["versions"]] == [1, 2] and kept["definition"]["name"] == "Kim's draft", kept


async def test_a_draft_saved_between_the_routes_read_and_its_write_is_not_written_over(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route reads the workflow, checks the definition, asks other services, then stores the version. A draft that
    lands in between must refuse the store, so the compare belongs to the write: a compare made on the route's own
    read passes here and writes over the draft."""
    stored = DefinitionStore.publish
    between = ["Kim's draft"]

    async def publish(self: DefinitionStore, workflow_id: str, **kw: Any) -> tuple[int, bool]:
        if between:
            # The other person's save, after the route read the workflow and before the route stores its version.
            theirs = definition(workflow_id) | {"name": between.pop()}
            await stored(
                self,
                workflow_id,
                name=theirs["name"],
                definition=theirs,
                digest="k" * 64,
                now=kw["now"],
                by="kim@harborpine.example",
                team=kw["team"],
            )
        return await stored(self, workflow_id, **kw)

    c, _ = stack
    first = await _apply(c, BUILDER, "First")
    assert first.status_code == 201, first.text
    monkeypatch.setattr(DefinitionStore, "publish", publish)
    late = await _apply(c, BUILDER, "Made on version 1", first.json()["data"])
    assert late.status_code == 409 and late.json()["error"]["code"] == "stale_base", late.text
    assert not between, "the route stored no version through DefinitionStore.publish"
    assert late.json()["error"]["details"]["savedBy"] == "kim@harborpine.example", late.text
    kept = await _read(c)
    assert [v["version"] for v in kept["versions"]] == [1, 2] and kept["definition"]["name"] == "Kim's draft", kept


async def test_another_teams_builder_naming_a_version_is_not_told_who_saved_the_workflow(
    stack: Stack,  # noqa: F811
) -> None:
    c, _ = stack
    read_at = await _one_then_kims_two(c)
    unnamed = await _apply(c, OTHER_TEAM, "Another team's")
    assert (unnamed.status_code, unnamed.json()["error"]["code"]) == (409, "workflow_owned"), unnamed.text
    # On an older version and on the newest one: the answer is the one an apply naming no version gets.
    newest = await _read(c)
    for base in (read_at, {"version": newest["version"], "digest": newest["digest"]}):
        named = await _apply(c, OTHER_TEAM, "Another team's", base)
        assert (named.status_code, named.json()["error"]["code"]) == (409, "workflow_owned"), named.text
        assert "savedBy" not in named.text and newest["versions"][-1]["createdBy"] not in named.text, named.text
    assert (await _read(c))["definition"]["name"] == "Kim's draft"
