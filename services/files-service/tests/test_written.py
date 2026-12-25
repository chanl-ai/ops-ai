# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A written document (a letter an agent drafts section by section), by failure mode, through the routes only:
a member with no right to the team's files opening one by its id (W1); another team reaching one (W2); a write
made from an old revision overwriting a newer one (W3); a section write disturbing its neighbours (W4); raw HTML
kept as markup (W5); a draft stopped half way losing what was finished (W6); a repeated write adding a revision
(W7); two documents with the same text becoming one file (W8); each section write showing people a new version
number (W9).

The request and reply names these tests hold the routes to are all in `start`, `write` and `read` below."""

from __future__ import annotations

from typing import Any

import httpx

from tests import test_api
from tests.test_api import OPS, SECURITY, Client, _data  # pyright: ignore[reportPrivateUsage]

# The files tests' app fixture, defined beside the API tests.
client = test_api.client

WRITTEN = "/v1/files/written"
OUTLINE = [
    {"key": "cash", "title": "Your cash holding"},
    {"key": "education", "title": "Education plan"},
    {"key": "next", "title": "Next meeting"},
]
# Text a careless store changes: letters outside ASCII, a character outside the basic plane, spaces at the end.
CASH = "Cash is 18% of the portfolio, about 4 200 €.  \nNo change since Zoë's review. 🌱\n"
NEXT = "Nästa möte: to confirm.\t \n\n"
EDUCATION = "We discussed saving for two children."


async def start(
    c: httpx.AsyncClient,
    *,
    turn: str = "turn_1",
    outline: list[dict[str, str]] | None = None,
    headers: dict[str, str] = OPS,
) -> dict[str, Any]:
    """Starts a document with empty sections. Reply: `id`, `revision`, `version`, `sections`."""
    body = {
        "title": "Annual review letter",
        "threadId": "thr_review",
        "turnId": turn,
        "sections": outline or OUTLINE,
    }
    r = await c.post(WRITTEN, json=body, headers=headers)
    assert r.status_code == 201, f"POST {WRITTEN} answered {r.status_code}: {r.text[:200]}"
    return _data(r)


async def write(
    c: httpx.AsyncClient,
    doc: str,
    key: str,
    text: str,
    *,
    base: int,
    turn: str | None = "turn_1",
    headers: dict[str, str] = OPS,
) -> httpx.Response:
    """Writes one section from the revision the writer last read. `turn` None is a person typing, outside any turn.
    Reply: `revision` (moves on every stored write) and `version` (the number people see)."""
    body: dict[str, Any] = {"baseRevision": base, "text": text, "sources": []}
    if turn is not None:
        body["turnId"] = turn
    return await c.put(f"{WRITTEN}/{doc}/sections/{key}", json=body, headers=headers)


async def written(
    c: httpx.AsyncClient, doc: str, key: str, text: str, *, base: int, turn: str | None = "turn_1"
) -> Any:
    r = await write(c, doc, key, text, base=base, turn=turn)
    assert r.status_code == 200, f"PUT section {key} answered {r.status_code}: {r.text[:200]}"
    return _data(r)


async def read(c: httpx.AsyncClient, doc: str, *, revision: int | None = None) -> dict[str, Any]:
    """The document as stored. Reply: `id`, `revision`, `version`, `sections` [{`key`, `title`, `text`,
    `changedRevision`}]."""
    r = await c.get(f"{WRITTEN}/{doc}", params={} if revision is None else {"revision": revision}, headers=OPS)
    assert r.status_code == 200, f"GET {WRITTEN}/{doc} answered {r.status_code}: {r.text[:200]}"
    return _data(r)


def texts(doc: dict[str, Any]) -> dict[str, str]:
    return {s["key"]: s["text"] for s in doc["sections"]}


async def stored_bytes(c: httpx.AsyncClient, doc: str) -> str:
    """The file's own bytes, which a download, a hold and a PDF are made from."""
    r = await c.get(f"/v1/files/{doc}/content", headers=OPS)
    assert r.status_code == 200, r.text[:200]
    return r.content.decode()


async def version_count(c: httpx.AsyncClient, doc: str) -> int:
    return int(_data(await c.get(f"/v1/files/{doc}", headers=OPS))["versionCount"])


async def letter(c: httpx.AsyncClient) -> tuple[str, int]:
    """A letter with all three sections written in one turn: its id and its revision."""
    doc = await start(c)
    revision = doc["revision"]
    for key, text in (("cash", CASH), ("education", EDUCATION), ("next", NEXT)):
        revision = (await written(c, doc["id"], key, text, base=revision))["revision"]
    return doc["id"], revision


async def test_a_member_with_no_right_to_files_opens_no_written_document_by_its_id(client: Client) -> None:
    """W1. One file asked by id skips files.view so a chat user opens their own attachment; a written document is
    the team's work, so each by-id read of one asks for it, and so does a write."""
    async with client() as builder:
        doc, revision = await letter(builder)
        assert texts(await read(builder, doc))["cash"] == CASH
        assert CASH in await stored_bytes(builder, doc)
    async with client(role="chat_user") as chatter:
        refused = [
            await chatter.get(f"{WRITTEN}/{doc}", headers=OPS),
            await chatter.get(f"/v1/files/{doc}", headers=OPS),
            await chatter.get(f"/v1/files/{doc}/content", headers=OPS),
            await chatter.post(f"/v1/files/{doc}/download-url", headers=OPS),
            await write(chatter, doc, "cash", "Cash is 3%.", base=revision, turn=None),
        ]
    assert [r.status_code for r in refused] == [403] * 5, [r.text[:80] for r in refused]
    assert {r.json()["error"]["code"] for r in refused} == {"role_required"}


async def test_another_teams_written_document_is_missing_on_its_own_routes(client: Client) -> None:
    """W2. The file routes are held by test_another_teams_file_is_missing_on_every_route; these are the new ones."""
    async with client() as c:
        doc, revision = await letter(c)
        refused = [
            await c.get(f"{WRITTEN}/{doc}", headers=SECURITY),
            await write(c, doc, "cash", "Cash is 3%.", base=revision, headers=SECURITY),
        ]
        assert [r.status_code for r in refused] == [404] * 2, [r.text[:80] for r in refused]
        assert texts(await read(c, doc))["cash"] == CASH


async def test_a_write_from_an_old_revision_is_refused_with_the_outline_and_changes_nothing(client: Client) -> None:
    """W3. A person shortens one section while an agent's later turn still holds the revision it read before."""
    async with client() as c:
        doc, seen = await letter(c)
        typed = (await written(c, doc, "education", "Two children; a plan each.", base=seen, turn=None))["revision"]
        count = await version_count(c, doc)

        late = await write(c, doc, "next", "Next meeting: 4 March.", base=seen, turn="turn_2")

        assert late.status_code == 409, late.text[:200]
        details = late.json()["error"]["details"]
        changed = {s["key"]: s["changedRevision"] for s in details["sections"]}
        assert details["revision"] == typed and list(changed) == ["cash", "education", "next"], details
        assert changed["education"] == typed and changed["cash"] < typed and changed["next"] < typed, details
        after = await read(c, doc)
        assert (after["revision"], texts(after)["next"], await version_count(c, doc)) == (typed, NEXT, count)


async def test_a_section_write_leaves_every_other_section_as_it_was(client: Client) -> None:
    """W4. Sections are ranges of one stored text, so a write of a different length must move the ranges after it
    without touching their characters."""
    longer = "Vi sparar till två barn: 250 € i månaden, från januari. 🎓 " * 4
    async with client() as c:
        doc, revision = await letter(c)
        before = texts(await read(c, doc))
        assert (before["cash"], before["next"]) == (CASH, NEXT)

        await written(c, doc, "education", longer, base=revision, turn="turn_2")

        after = texts(await read(c, doc))
        assert after == {"cash": CASH, "education": longer, "next": NEXT}
        whole = await stored_bytes(c, doc)
        assert CASH in whole and NEXT in whole and whole.index(CASH) < whole.index(longer) < whole.index(NEXT)


async def test_raw_html_in_a_section_is_stored_as_text(client: Client) -> None:
    """W5. The console's Markdown view parses raw HTML, so markup is escaped where it is stored and every reader of
    the text (the pane, a download, a PDF) gets it inert."""
    markup = "Fees: <script>alert(1)</script> and <img src=x onerror=alert(2)> are 1%."
    async with client() as c:
        doc = await start(c)
        await written(c, doc["id"], "cash", markup, base=doc["revision"])
        for kept in (texts(await read(c, doc["id"]))["cash"], await stored_bytes(c, doc["id"])):
            assert "<script" not in kept and "<img" not in kept, kept
            assert "&lt;script&gt;alert(1)&lt;/script&gt;" in kept and "are 1%." in kept, kept


async def test_a_draft_stopped_after_three_of_six_sections_keeps_those_three(client: Client) -> None:
    """W6. Each section is stored by its own write, so Stop (no further call) leaves a document that reads back."""
    outline = [{"key": f"s{n}", "title": f"Part {n}"} for n in range(1, 7)]
    parts = {f"s{n}": f"Part {n} of the review, written before the stop. {'é' * n}\n" for n in range(1, 4)}
    async with client() as c:
        doc = await start(c, outline=outline)
        revision = doc["revision"]
        for key, text in parts.items():
            revision = (await written(c, doc["id"], key, text, base=revision))["revision"]
    # A second app on the same database and storage: nothing of the first process is left.
    async with client() as c:
        kept = await read(c, doc["id"])
        assert texts(kept) == {**parts, "s4": "", "s5": "", "s6": ""}
        assert (kept["revision"], kept["version"]) == (revision, 1)
        whole = await stored_bytes(c, doc["id"])
        assert all(text in whole for text in parts.values()), whole


async def test_the_same_section_write_sent_twice_stores_one_revision(client: Client) -> None:
    """W7. A retried step sends the same section, text and base again; the second is answered with the first's
    revision and stores nothing."""
    async with client() as c:
        doc = await start(c)
        first = await written(c, doc["id"], "cash", CASH, base=doc["revision"])
        count = await version_count(c, doc["id"])

        again = await written(c, doc["id"], "cash", CASH, base=doc["revision"])

        assert (again["revision"], again["version"]) == (first["revision"], first["version"]), again
        assert first["revision"] > doc["revision"]
        assert (await read(c, doc["id"]))["revision"] == first["revision"]
        assert await version_count(c, doc["id"]) == count


async def test_two_written_documents_with_the_same_text_are_two_files(client: Client) -> None:
    """W8. Uploads with the same bytes complete as one file; two letters never do, or an edit to one client's letter
    changes another's."""
    async with client() as c:
        one, first = await letter(c)
        two, _ = await letter(c)
        assert one != two
        assert await stored_bytes(c, one) == await stored_bytes(c, two)
        assert await version_count(c, one) == await version_count(c, two)

        count = await version_count(c, two)

        await written(c, one, "education", "Two children.", base=first, turn="turn_2")

        assert texts(await read(c, one))["education"] == "Two children."
        assert texts(await read(c, two)) == {"cash": CASH, "education": EDUCATION, "next": NEXT}
        assert await version_count(c, two) == count


async def test_every_write_of_one_turn_shows_one_version_and_the_next_turn_the_next(client: Client) -> None:
    """W9. A new three-section letter reads v1, not v4; one later edit makes it v2. The revision still moves on
    every write, so an earlier one can be read back."""
    async with client() as c:
        doc = await start(c)
        seen = [doc]
        for key, text in (("cash", CASH), ("education", EDUCATION), ("next", NEXT)):
            seen.append(await written(c, doc["id"], key, text, base=seen[-1]["revision"]))
        revisions = [s["revision"] for s in seen]
        assert [s["version"] for s in seen] == [1, 1, 1, 1], seen
        assert revisions == sorted(set(revisions)), revisions

        edit = await written(c, doc["id"], "education", "Two children.", base=revisions[-1], turn="turn_2")

        assert (edit["version"], (await read(c, doc["id"]))["version"]) == (2, 2)
        earlier = await read(c, doc["id"], revision=revisions[-1])
        assert (earlier["version"], texts(earlier)["education"]) == (1, EDUCATION)
