"""Readings, by failure mode: a file's bytes read again for a second caller or a second purpose; an old reading served
after the reader changed; another team given the reading of a file it cannot see; a scan read inside the request, or
never reported when it ends; a long read starting over after a restart; one team's bulk upload holding up another's;
OCR missing with nothing saying so; a reading kept after the last file holding its bytes is deleted; a file with no
reader failing without a reason; an OpenDocument or rich text file refused where no converter runs, or
its headings and tables lost; every page of a long PDF lost because measuring it outlasts one page's limit; and
the layout routes drifting from the reading they are drawn from."""

from __future__ import annotations

import io
import logging
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import sqlalchemy as sa
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy.ext.asyncio import AsyncEngine

import ops_documents.app as documents_app
from ops_documents import readings as readings_module
from ops_documents.readings import Readings, next_reading, settings_of
from ops_documents.store import ReadingsStore, documents_relay
from ops_documents.store.extractions import service_outbox
from ops_documents.store.readings import ReadingRow
from ops_files_client.testing import FakeFilesService
from ops_identity import dev_service_signer
from ops_identity.testing import TEST_TOKEN_TTL_S, service_token
from ops_ingest.reading import READER_VERSION, ReadingError, open_file, read, version_of
from ops_ingest.reading.pdf import PdfFile
from ops_store import isolation

from .conftest import OPS, Make, tenant_outbox
from .test_extractions import NOTICE, Floor, Models

SCANNED = Path(__file__).resolve().parents[3] / "packages" / "ops_ingest" / "tests" / "fixtures" / "scanned.pdf"
requires_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract binary not on PATH")


@pytest.fixture
def content_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each time a file's bytes are read from the faked files-service, by file id."""
    seen: list[str] = []
    real = FakeFilesService.handle

    def counted(self: FakeFilesService, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/content"):
            seen.append(request.url.path.split("/")[3])
        return real(self, request)

    monkeypatch.setattr(FakeFilesService, "handle", counted)
    return seen


def token(tenant: str, *scopes: str, team: str = "team_ops") -> dict[str, str]:
    t = service_token(
        dev_service_signer(),
        service="agents",
        audience="documents",
        tenant_id=tenant,
        scopes=list(scopes),
        team_id=team,
        ttl_s=TEST_TOKEN_TTL_S,
    )
    return {"Authorization": f"Bearer {t}"}


def pages_pdf(count: int) -> bytes:
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=LETTER)
    for n in range(1, count + 1):
        c.drawString(72, 700, f"Section {n} of the overdraft policy")
        c.showPage()
    c.save()
    return buf.getvalue()


async def ask(c: httpx.AsyncClient, file_id: str, headers: dict[str, str] = OPS, **body: Any) -> httpx.Response:
    return await c.post("/v1/documents/readings", json={"fileId": file_id, **body}, headers=headers)


async def test_a_second_read_of_the_same_bytes_reads_nothing(make: Make, content_reads: list[str]) -> None:
    s = make(Models(), Floor())
    async with s.client as c:
        fid = await s.stored(NOTICE)
        first = await ask(c, fid)
        again = await ask(c, fid)
        layout = await c.post("/v1/documents/layout", json={"fileId": fid, "ocr": True}, headers=OPS)
    body = first.json()["data"]
    assert first.status_code == 200 and body["status"] == "done", first.text
    assert body["pages"][0]["text"].startswith("Invoice INV-2207") and body["readerVersion"] == version_of("text/plain")
    assert again.json()["data"]["pages"] == body["pages"] and layout.status_code == 200
    assert content_reads == [fid], "read once; the second ask and the layout come from the stored reading"


async def test_a_changed_reader_reads_the_bytes_again(
    make: Make, content_reads: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    s = make(Models(), Floor())
    async with s.client as c:
        fid = await s.stored(NOTICE)
        await ask(c, fid)
        monkeypatch.setattr(readings_module, "READER_VERSION", "reading-test")
        changed = (await ask(c, fid)).json()["data"]
    assert changed["readerVersion"] == "reading-test" and content_reads == [fid, fid], content_reads


async def test_another_teams_file_has_no_reading_though_its_bytes_are_read(make: Make) -> None:
    s = make(Models(), Floor())
    async with s.client as c:
        mine = await s.stored(NOTICE)
        theirs = await s.stored(NOTICE, team="team_cards")
        await ask(c, mine)
        other = await ask(c, theirs)
        peek = await c.get(f"/v1/documents/readings/{theirs}", headers=OPS)
    assert other.status_code == 404 and peek.status_code == 404, (other.text, peek.text)


@requires_tesseract
async def test_a_scan_is_read_in_the_background_and_reported(make: Make, engine: AsyncEngine) -> None:
    s = make(Models(), Floor())
    async with s.client as c:
        fid = await s.stored(SCANNED.read_bytes(), name="scanned.pdf", mime="application/pdf")
        asked = await ask(c, fid)
        readings = s.extractor.readings
        assert readings is not None
        await readings.drain()
        done = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
        page = (await c.get(f"/v1/documents/readings/{fid}", params={"page": 1}, headers=OPS)).json()["data"]
    assert asked.status_code == 202 and asked.json()["data"]["status"] == "queued", asked.text
    assert done["status"] == "done" and done["pages"][0]["source"] == "ocr", done
    assert "LATE PAYMENT FEE" in page["pages"][0]["text"].upper() and len(page["pages"]) == 1
    mine = service_outbox.c.tenant_id == s.tenant
    events = await tenant_outbox(
        engine, s.tenant, sa.select(service_outbox.c.name, service_outbox.c.payload).where(mine)
    )
    finished = [e["payload"] for e in events if e["name"] == "reading.finished"]
    assert [(p["fileId"], p["settingsKey"]) for p in finished] == [(fid, "auto:eng")], events


async def test_a_long_read_carries_on_from_its_next_page_after_a_restart(
    make: Make, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = make(Models(), Floor())
    data = pages_pdf(8)
    async with s.client as c:
        fid = await s.stored(data, name="policy.pdf", mime="application/pdf")
        info = await s.files.client(service="documents").get(s.tenant, "team_ops", fid)
        whole = read(data, filename="policy.pdf", settings=settings_of("auto"))
        store = ReadingsStore(engine)
        with isolation.scope(s.tenant, "team_ops"):
            row = await store.queue(
                info.digest, READER_VERSION, "auto:eng", file_id=fid, team="team_ops", actor="x", at=_now()
            )
            await store.link(fid, "team_ops", info.digest, _now())
            await store.start(row, at=_now())
            await store.opened(row, pages_total=8, facts=whole.facts.model_dump(mode="json", by_alias=True))
            for page in whole.pages[:3]:
                await store.save_page(row, page.number, page.model_dump(mode="json", by_alias=True))
        # The process stopped after page 3; a new one starts and resumes.
        pages_read: list[int] = []
        real_open = open_file

        def watched(*args: Any, **kw: Any) -> Any:
            opened = real_open(*args, **kw)
            reader = opened.__enter__()
            real_page = reader.page

            def page(n: int) -> Any:
                pages_read.append(n)
                return real_page(n)

            reader.page = page  # pyright: ignore[reportAttributeAccessIssue]
            return _Entered(opened, reader)

        monkeypatch.setattr(readings_module, "open_file", watched)
        # A restart resumes every tenant's unfinished readings; another test's row left pending (a reading whose start
        # was refused) is not this restart's, so the resume sees this test's tenant only.
        every_pending = store.pending

        async def this_tenants() -> list[ReadingRow]:
            return [r for r in await every_pending() if r.tenant_id == s.tenant]

        monkeypatch.setattr(store, "pending", this_tenants)
        restarted = Readings(s.extractor.files, store)
        assert await restarted.resume() == 1
        await restarted.drain()
        done = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    assert pages_read == [4, 5, 6, 7, 8], pages_read
    assert done["status"] == "done" and [p["number"] for p in done["pages"]] == list(range(1, 9)), done


@pytest.mark.parametrize(("page_s", "status"), [(1.0, "done"), (0.0, "failed")])
async def test_a_pdf_slow_to_measure_is_read_whole_or_fails_once_with_the_reason(
    make: Make, monkeypatch: pytest.MonkeyPatch, page_s: float, status: str
) -> None:
    real = PdfFile._measure  # pyright: ignore[reportPrivateUsage]

    def slow(self: PdfFile) -> Any:
        if self._sizes is None:  # pyright: ignore[reportPrivateUsage]
            time.sleep(1.2)
        return real(self)

    monkeypatch.setattr(PdfFile, "_measure", slow)
    monkeypatch.setattr(readings_module, "MEASURE_PAGE_S", page_s, raising=False)
    s = make(Models(), Floor())
    readings = s.extractor.readings
    assert readings is not None
    readings.page_timeout_s = 0.6
    async with s.client as c:
        fid = await s.stored(pages_pdf(8), name="policy.pdf", mime="application/pdf")
        await ask(c, fid)
        await readings.drain()
        got = (await c.get(f"/v1/documents/readings/{fid}", headers=OPS)).json()["data"]
    assert got["status"] == status, got
    if status == "failed":
        assert got["error"]["code"] == "too_slow", got
    else:
        assert [p["source"] for p in got["pages"]] == ["text"] * 8, got


class _Entered:
    def __init__(self, cm: Any, reader: Any) -> None:
        self.cm, self.reader = cm, reader

    def __enter__(self) -> Any:
        return self.reader

    def __exit__(self, *exc: object) -> None:
        self.cm.__exit__(*exc)


def _now() -> Any:
    from datetime import UTC, datetime  # noqa: PLC0415

    return datetime.now(UTC)


def _row(team: str, n: int) -> ReadingRow:
    return ReadingRow.model_validate({
        "tenant_id": "t", "file_digest": f"d{team}{n}", "reader_version": READER_VERSION, "settings_key": "auto:eng",
        "status": "queued", "pages_total": None, "pages_done": 0, "facts": None, "error_code": None, "error": None,
        "attempts": 0, "file_id": "f", "team": team, "actor": "x", "duration_ms": None,
    })  # fmt: skip


def test_one_teams_bulk_upload_does_not_hold_up_another() -> None:
    queued = [*(_row("team_a", n) for n in range(50)), _row("team_b", 0)]
    started: list[str] = []
    running: list[str] = []
    while len(started) < 3:
        i = next_reading(queued, running)
        assert i is not None
        row = queued.pop(i)
        started.append(row.team)
        running.append(row.team)
        if len(running) == 2:
            running.pop(0)  # the oldest of the two slots ends
    assert started.index("team_b") < 2, started


async def test_health_says_degraded_without_ocr(make: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents_app, "ocr_installed", lambda: False)
    s = make(Models(), Floor())
    async with s.client as c:
        health = await c.get("/health")
    assert health.status_code == 200 and health.json() == {"status": "degraded", "reason": "ocr"}, health.text


async def test_a_reading_goes_with_the_teams_last_file_of_its_bytes(make: Make) -> None:
    s = make(Models(), Floor())
    risk = token(s.tenant, "documents:run", team="team_risk")
    async with s.client as c:
        mine = await s.stored(NOTICE)
        theirs = await s.stored(NOTICE, team="team_risk")
        await ask(c, mine)
        await ask(c, theirs, headers=risk)
        s.files.files.pop(mine)
        gone = await c.post("/v1/documents/purge", json={"fileId": mine}, headers=token(s.tenant, "documents:delete"))
        kept = await c.get(f"/v1/documents/readings/{theirs}", headers={"X-Team-Id": "team_risk"})
    assert gone.status_code == 200 and gone.json()["data"]["readings"] == 1, gone.text
    assert kept.json()["data"]["status"] == "done", "another team's reading of the same bytes is its own"


async def test_a_file_with_no_reader_fails_with_its_reason(make: Make) -> None:
    s = make(Models(), Floor())
    async with s.client as c:
        fid = await s.stored(b"PK\x03\x04 an archive", name="bundle.zip", mime="application/octet-stream")
        body = (await ask(c, fid)).json()["data"]
    assert body["status"] == "failed" and body["error"]["code"] == "unsupported_format", body
    assert "bundle" not in body["error"]["message"], body


def pandoc_file(folder: Path, ext: str, html: str) -> bytes:
    if shutil.which("pandoc") is None:
        pytest.fail("this test needs pandoc")
    page, file = folder / "page.html", folder / f"policy.{ext}"
    page.write_text(html)
    subprocess.run(["pandoc", str(page), "-s", "-o", str(file)], check=True)
    return file.read_bytes()


@pytest.mark.parametrize(
    ("ext", "mime"), [("odt", "application/vnd.oasis.opendocument.text"), ("rtf", "application/rtf")]
)
async def test_an_opendocument_or_rich_text_file_is_read_with_no_converter(
    make: Make, tmp_path: Path, ext: str, mime: str
) -> None:
    """The heading's words are ones the HTML reader takes for a banner when they name an element, so a heading read as
    page furniture fails here too."""
    data = pandoc_file(
        tmp_path,
        ext,
        "<h1>Cookie policy</h1><p>Cookies are kept for 30 days.</p>"
        "<table><tr><th>Kind</th><th>Days</th></tr><tr><td>Session</td><td>1</td></tr></table>",
    )
    s = make(Models(), Floor())
    async with s.client as c:
        body = (await ask(c, await s.stored(data, name=f"policy.{ext}", mime=mime))).json()["data"]
        cut = await s.stored(data[: len(data) // 2], name=f"cut.{ext}", mime=mime)
        short = (await ask(c, cut)).json()["data"]
    assert body["status"] == "done", body
    blocks = [b for p in body["pages"] for b in p["blocks"]]
    heading = next(b for b in blocks if b["kind"] == "heading")
    assert (heading["text"], heading["furniture"]) == ("Cookie policy", False), heading
    assert any(b["text"] == "Cookies are kept for 30 days." for b in blocks), blocks
    table = next(b for b in blocks if b["kind"] == "table")
    assert [cell["text"] for cell in table["cells"]] == ["Kind", "Days", "Session", "1"], table
    if ext == "odt":
        assert (short["status"], short["error"]["code"]) == ("failed", "unreadable_file"), short


async def test_reading_events_go_to_kb_and_agents_and_extraction_events_to_agents(engine: AsyncEngine) -> None:
    """kb-service indexes a file once its reading ends; agents-service wakes a Full text step parked on it."""
    sent: dict[str, list[str]] = {"agents": [], "kb": []}

    class Client:
        def __init__(self, name: str) -> None:
            self.name = name

        async def post(self, path: str, body: dict[str, Any], **_: Any) -> None:
            sent[self.name].append(str(body["name"]))

    send = documents_relay(engine, {"agents": Client("agents"), "kb": Client("kb")}).send
    for name in ("reading.finished", "extraction.finished", "reading.failed"):
        await send({"tenantId": "t", "body": {"name": name, "teamId": "team_ops"}})
    assert sent == {
        "agents": ["reading.finished", "extraction.finished", "reading.failed"],
        "kb": ["reading.finished", "reading.failed"],
    }, sent


async def test_the_layout_is_drawn_from_the_reading(make: Make) -> None:
    s = make(Models(), Floor())
    async with s.client as c:
        fid = await s.stored(NOTICE)
        before = (await c.get(f"/v1/documents/layout/{fid}", headers=OPS)).json()["data"]
        layout = (await c.post("/v1/documents/layout", json={"fileId": fid}, headers=OPS)).json()["data"]
        page = (await c.get(f"/v1/documents/layout/{fid}", params={"page": 1}, headers=OPS)).json()["data"]
        reading = (await c.get(f"/v1/documents/readings/{fid}", params={"ocr": "off"}, headers=OPS)).json()["data"]
    assert before is None and page["blocks"] == layout["blocks"], page
    assert layout["blocks"][0]["text"] == reading["pages"][0]["blocks"][0]["text"], (layout, reading)
    assert "unreadReason" not in layout["pages"][0], layout["pages"]


async def test_the_layout_says_why_a_page_was_not_read(make: Make) -> None:
    s = make(Models(), Floor())
    async with s.client as c:
        fid = await s.stored(SCANNED.read_bytes(), name="scan.pdf", mime="application/pdf")
        layout = (await c.post("/v1/documents/layout", json={"fileId": fid}, headers=OPS)).json()["data"]
        reading = (await c.get(f"/v1/documents/readings/{fid}", params={"ocr": "off"}, headers=OPS)).json()["data"]
    said = [p.get("unreadReason") for p in layout["pages"]]
    assert said and all(said) and said == [p["unreadReason"] for p in reading["pages"]], (layout["pages"], said)


async def test_a_failed_background_reading_is_logged_with_its_reason_but_not_the_files_name(
    make: Make, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="ops_documents.readings")
    s = make(Models(), Floor())

    def unreadable(*_: Any) -> Any:
        raise ReadingError("unreadable_file", "/srv/files/q3-loan-notes.pdf is damaged: q3-loan-notes.pdf has no xref")

    monkeypatch.setattr(Readings, "_open", staticmethod(unreadable))
    async with s.client as c:
        fid = await s.stored(pages_pdf(8), name="q3-loan-notes.pdf", mime="application/pdf")
        assert (await ask(c, fid)).status_code == 202
        readings = s.extractor.readings
        assert readings is not None
        await readings.drain()
    said: list[dict[str, Any]] = []
    for record in caplog.records:
        msg: object = record.msg
        if isinstance(msg, dict) and cast("dict[str, Any]", msg).get("event") == "reading_failed":
            said.append(cast("dict[str, Any]", msg))
    assert len(said) == 1 and "is damaged" in str(said[0].get("error")) and "has no xref" in str(said[0]), said
    assert "q3-loan-notes" not in str(said) and "/srv/files" not in str(said), said
