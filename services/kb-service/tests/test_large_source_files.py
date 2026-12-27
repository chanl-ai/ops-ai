"""Large files read through a connection's tools, by failure mode: a file too large to carry whole left out although
its size is taken; one over the limit asked for, or read before its size is seen; one that stops arriving half way
kept in part, or in place of the copy held; a large attachment left out, or opened beside another file; and a run that
brings in everything a source lists, however much."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_kb.store import KnowledgeStore
from ops_kb.tool_sources import Answer
from ops_service_kit.http import JsonValue
from ops_store import isolation

from . import test_tool_sources
from .pdfs import policy_pdf
from .test_bases_and_sources import data
from .test_tool_sources import GET, FakeTools, items, kb, source, sync

__all__ = ["kb"]  # The fixture, whose `tools` is the one below.

MB = 1024 * 1024
# The most the gateway carries inside an answer.
WHOLE = 25 * MB


def pdf_of(size: int, text: str) -> bytes:
    """A one-page PDF of exactly `size` bytes that says `text`: the rest is comment lines, which a reader skips."""
    head, end = policy_pdf("Branch manual", [("1 Cards", text)]).rsplit(b"startxref", 1)
    end = b"startxref" + end
    lines, rest = divmod(size - len(head) - len(end), 100)
    return head + (b"%" + b" " * 98 + b"\n") * lines + b"%" * (rest - 1) + b"\n" * (rest > 0) + end


class LargeFileTools(FakeTools):
    """A gateway that refuses to carry a file over `WHOLE` inside its answer and streams it through `opened`. An
    article's `file` holds its bytes and `says` the size the opened answer names, when the listing has it wrong."""

    def __init__(self) -> None:
        super().__init__()
        self.articles = {}
        self.large_attachments: dict[str, dict[str, Any]] = {}
        # The bytes of each file's body handed out, by item id.
        self.sent: dict[str, int] = {}
        # Items whose next body stops arriving half way.
        self.breaks: set[str] = set()
        # Files open now, and the most that were at once.
        self.open_now = self.open_most = 0

    def add(self, item_id: str, title: str, day: int, *, size: int, **more: Any) -> None:
        """Lists an article at `size` bytes, changed on `day`; one already listed becomes its next version."""
        stamp = f"2026-10-{day:02}T09:00:00Z"
        self.articles[item_id] = {"title": title, "updated_at": stamp, "body": "", "listed": {"size": size}, **more}

    def attach(self, item_id: str, title: str, *, size: int, file: bytes) -> None:
        """An attachment its parent names at `size` bytes."""
        self.large_attachments[item_id] = {
            "title": title, "updated_at": "2026-10-01T09:00:00Z", "size": size, "file": file,
        }  # fmt: skip

    def item(self, item_id: str) -> dict[str, Any]:
        return self.articles.get(item_id) or self.large_attachments[item_id]

    async def call(self, tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str) -> Answer:
        if tool == GET and len(self.item(str(args["id"])).get("file", b"")) > WHOLE:
            self.calls.append((tool, dict(args)))
            return Answer(False, code="RESPONSE_TOO_LARGE", message="The answer is larger than 25 MB.")
        return await super().call(tenant_id, team_id, tool, args, act=act)

    @asynccontextmanager
    async def opened(
        self, tenant_id: str, team_id: str, tool: str, args: dict[str, Any], *, act: str
    ) -> AsyncGenerator[Answer]:
        self.calls.append((tool, dict(args)))
        item_id = str(args["id"])
        article = self.item(item_id)
        kids = {k: self.large_attachments[k] for k in article.get("children", [])}
        output: dict[str, JsonValue] = {
            "id": item_id,
            "title": article["title"],
            "updated_at": article["updated_at"],
            "mime": "application/pdf",
            "encoding": "stream",
            "size": article.get("says", len(article["file"])),
            "children": [
                {"id": k, "title": v["title"], "updated_at": v["updated_at"], "size": v["size"]}
                for k, v in kids.items()
            ],
        }
        self.open_now += 1
        self.open_most = max(self.open_most, self.open_now)
        try:
            yield Answer(True, output, body=self.body(item_id, article["file"]))
        finally:
            self.open_now -= 1

    async def body(self, item_id: str, file: bytes) -> AsyncIterator[bytes]:
        half = len(file) // 2 if item_id in self.breaks else None
        for at in range(0, len(file), MB):
            if half is not None and at >= half:
                from ops_sources import BrokeOff  # noqa: PLC0415

                self.breaks.discard(item_id)
                raise BrokeOff("The file stopped arriving before its last byte.")
            chunk = file[at : at + MB]
            self.sent[item_id] = self.sent.get(item_id, 0) + len(chunk)
            yield chunk


@pytest.fixture
def tools() -> LargeFileTools:
    return LargeFileTools()


@pytest.fixture
def stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder the `kb` fixture keeps its files in."""

    def folder(prefix: str) -> str:
        del prefix
        return str(tmp_path)

    monkeypatch.setattr(test_tool_sources, "mkdtemp", folder)
    return tmp_path


@pytest.fixture
def one_mb_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sync brings in 1 MB at most. Requested before the client is built, which reads it."""
    monkeypatch.setenv("OPS_KB_SYNC_RUN_MB", "1")


async def base_on(kb: httpx.AsyncClient, source_id: str) -> str:
    body = {"name": "Card help", "owner": "james@harborpine.example", "sourceIds": [source_id]}
    return data(await kb.post("/v1/knowledge-bases", json=body), 201)["id"]


async def answers(kb: httpx.AsyncClient, base_id: str, question: str) -> str:
    """The text of every passage a search of the base answers with."""
    asked = {"kbIds": [base_id], "question": question}
    return " ".join(p["text"] for p in data(await kb.post("/v1/knowledge-bases/search", json=asked))["passages"])


async def test_a_file_up_to_the_limit_is_indexed_and_one_over_it_is_named_with_none_of_it_read(
    kb: httpx.AsyncClient, tools: LargeFileTools
) -> None:
    """A file over 25 MB was left out of every sync, though files of up to 50 MB are read when they are uploaded."""
    tools.add("grown", "Rate history", 1, size=60, body="<p>The savings rate was two percent in spring.</p>")
    src = await source(kb)
    base = await base_on(kb, src["id"])
    assert (await sync(kb, src["id"]))["status"] == "success"
    manual = pdf_of(40 * MB, "The vault opens at nine with two keys.")
    tools.add("manual", "Branch manual", 2, size=len(manual), file=manual)
    tools.add("archive", "Card archive", 3, size=60 * MB, file=manual)
    tools.add("hours", "Opening hours", 4, size=30, body="<p>Open from nine to five.</p>")
    tools.add("grown", "Rate history", 5, size=40 * MB, file=manual, says=60 * MB)
    run = await sync(kb, src["id"])
    held = {title: (i["status"], i["version"]) for title, i in (await items(kb, src["id"])).items()}
    assert held == dict.fromkeys(["Branch manual", "Opening hours", "Rate history"], ("indexed", "v1")), run
    assert "two percent" in await answers(kb, base, "savings rate in spring"), "the copy held still answers"
    assert "archive" not in tools.got(), "a file listed over the limit is never asked for"
    assert tools.sent == {"manual": len(manual)}, "a file whose answer says it is over the limit is not read"
    named = {e["itemTitle"]: e["message"] for e in run["errors"]}
    assert set(named) == {"Card archive", "Rate history"}, run
    assert all("60.0 MB" in said and "50 MB" in said for said in named.values()), named
    assert run["status"] == "partial", run


async def test_a_file_that_stops_arriving_half_way_leaves_the_copy_held_until_the_next_sync_brings_it_in(
    stored: Path, kb: httpx.AsyncClient, tools: LargeFileTools
) -> None:
    question = "where to unlock a frozen debit card"

    def files() -> set[Path]:
        return {p for p in stored.rglob("*") if p.is_file()}

    first = pdf_of(26 * MB, "Unlock a frozen debit card at any branch counter.")
    tools.add("manual", "Branch manual", 1, size=len(first), file=first)
    src = await source(kb)
    base = await base_on(kb, src["id"])
    run = await sync(kb, src["id"])
    assert run["status"] == "success" and "branch counter" in await answers(kb, base, question), run

    before = files()
    second = pdf_of(27 * MB, "Unlock a frozen debit card in the mobile app.")
    tools.add("manual", "Branch manual", 2, size=len(second), file=second)
    tools.breaks, tools.sent = {"manual"}, {}
    broken = await sync(kb, src["id"])
    assert 0 < tools.sent["manual"] < len(second), tools.sent
    assert (broken["status"], [e["itemTitle"] for e in broken["errors"]]) == ("partial", ["Branch manual"]), broken
    assert files() == before, "nothing of the half file is stored"
    kept = (await items(kb, src["id"]))["Branch manual"]
    assert (kept["version"], kept["status"]) == ("v1", "indexed"), kept
    assert "branch counter" in await answers(kb, base, question)

    again = await sync(kb, src["id"])
    assert (again["status"], again["counts"]["upserted"]) == ("success", 1), again
    assert (await items(kb, src["id"]))["Branch manual"]["version"] == "v2"
    found = await answers(kb, base, question)
    assert "mobile app" in found and "branch counter" not in found, found


async def test_a_large_attachment_comes_in_under_its_page_with_one_file_open_at_a_time(
    kb: httpx.AsyncClient, tools: LargeFileTools, engine: AsyncEngine, tenant: str
) -> None:
    page = pdf_of(26 * MB, "The vault opens at nine with two keys.")
    plan = pdf_of(27 * MB, "The side door stays locked after six.")
    tools.add("manual", "Branch manual", 1, size=len(page), file=page, children=["plan", "scans"])
    tools.attach("plan", "Floor plan", size=len(plan), file=plan)
    tools.attach("scans", "Card scans", size=60 * MB, file=plan)
    src = await source(kb)
    run = await sync(kb, src["id"])
    with isolation.tenant_wide("test: the source's items as stored", tenant_id=tenant):
        rows = {i.path: i for i in await KnowledgeStore(engine).items(tenant, source_ids=[src["id"]])}
    assert {path: i.status for path, i in rows.items()} == {"manual": "indexed", "plan": "indexed"}, run
    assert rows["plan"].parent_id == rows["manual"].id, rows["plan"]
    assert tools.got() == ["manual", "plan"], "an attachment listed over the limit is never asked for"
    [named] = run["errors"]
    assert named["itemTitle"] == "Card scans" and "60.0 MB" in named["message"], named
    assert run["status"] == "partial", run
    assert tools.open_most == 1, "a file is closed before the next is opened"


@pytest.mark.usefixtures("one_mb_runs")
async def test_a_sync_stops_at_the_most_one_run_brings_in_and_the_next_brings_the_rest(
    kb: httpx.AsyncClient, tools: LargeFileTools
) -> None:
    tools.add("hours", "Opening hours", 1, size=2 * MB, body="<p>Open from nine to five.</p>")
    tools.add("fees", "Card fees", 2, size=2 * MB, body="<p>No fee in the first year.</p>")
    src = await source(kb)
    run = await sync(kb, src["id"])
    assert (run["status"], set(await items(kb, src["id"]))) == ("partial", {"Opening hours"}), run
    assert any("brought in 2 MB" in line for line in run["log"]), run["log"]
    rest = await sync(kb, src["id"])
    assert (rest["status"], set(await items(kb, src["id"]))) == ("success", {"Opening hours", "Card fees"}), rest
