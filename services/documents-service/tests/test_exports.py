# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Downloading a written document as Word, PowerPoint and PDF, with files-service and documents-service as an install
runs them: each its
own process, signed tokens between them, and a stand-in for platform-service that signs the acting-for tokens."""

from __future__ import annotations

import asyncio
import io
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import zipfile
import zlib
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx
import pytest
import sqlalchemy as sa
from docx import Document
from docx.oxml.ns import qn
from pptx import Presentation
from sqlalchemy.ext.asyncio import create_async_engine

from ops_access import BUILTIN_GRIDS, encode_grid
from ops_documents.exports import ExportIn, Exports
from ops_documents.store import ExportsStore
from ops_documents.store.exports import ExportRow, documents_exports
from ops_documents.store.jobs import documents_jobs
from ops_identity.testing import TEST_TOKEN_TTL_S, service_token
from ops_policy import Ed25519Signer, mint
from ops_policy.tokens import claims_of
from ops_service_kit.errors import Unprocessable
from ops_service_kit.settings import Settings
from ops_store import isolation

SERVICES = Path(__file__).resolve().parents[2]
TEAM = "team_ops"
MAKER, OTHER = "james@bank.test", "lena@bank.test"
WRITTEN = "/v1/files/written"
PEOPLE = Ed25519Signer.generate("platform-test-1")
SIGNERS = {name: Ed25519Signer.generate(f"svc-{name}-1") for name in ("documents", "files", "tools")}


def _png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00" + b"\x10\x60\x40" * 2 + b"\x00" + b"\x10\x60\x40" * 2)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


PNG = _png()


def _who(email: str) -> str:
    return f"usr_{email.split('@', maxsplit=1)[0]}"


def _person(email: str, tenant: str, *, audience: str, act: str | None = None, role: str = "builder") -> str:
    claims: dict[str, Any] = {
        "sub": _who(email),
        "email": email,
        "name": email,
        "tenant_id": tenant,
        "aud": audience,
        "perm_version": 1,
        "roles": {TEAM: role},
        "access": {TEAM: [role]},
        "grids": {role: encode_grid(BUILTIN_GRIDS.get(role, []))},
    }
    claims |= {"kind": "acting_for", "team_id": TEAM, "act": {"sub": act}} if act else {"team_ids": [TEAM]}
    return mint(claims, PEOPLE, ttl_s=TEST_TOKEN_TTL_S)


@dataclass
class Platform:
    """platform-service, as the two services ask it: keys, acting-for tokens, API keys and team rules."""

    # Addresses no longer in the team: no token is signed for them.
    left: set[str] = field(default_factory=set[str])
    # Addresses whose role holds no document cell, as the token signed for them says.
    bare: set[str] = field(default_factory=set[str])
    tenant: str = ""

    def answer(self, url: str, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, Any] | bytes]:
        path = url.split("?", maxsplit=1)[0]
        asked = json.loads(body or b"{}")
        if path == "/.well-known/jwks.json":
            return 200, {"keys": [PEOPLE.verifier("").public_jwk()]}
        data: dict[str, Any] = {"key": path.rsplit("/", 1)[-1], "value": {}}
        if path == "/v1/permission-version":
            data = {"permissionVersion": 1}
        elif path == "/v1/auth/introspect":
            data = {
                "sub": _who(MAKER),
                "email": MAKER,
                "tenantId": self.tenant,
                "teamId": TEAM,
                "scopes": ["read", "write"],
            }
        elif path == "/v1/acting-for-tokens":
            caller = claims_of(headers["authorization"].removeprefix("Bearer "))
            email = str(asked["email"])
            if email in self.left:
                return 403, {"success": False, "error": {"code": "forbidden", "message": "Not in the team."}}
            role = "bare" if email in self.bare else "builder"
            token = _person(email, caller["tenant_id"], audience=asked["audience"], act=caller["sub"], role=role)
            data = {"token": token, "expiresAt": time.time() + 60}
        return 200, {"success": True, "data": data}


@dataclass
class PdfMaker:
    """The converter worker: a PDF for each file it is sent, after the answers waiting in `first`."""

    first: list[int] = field(default_factory=list[int])
    got: list[tuple[str, bytes]] = field(default_factory=list[tuple[str, bytes]])

    def answer(self, url: str, headers: dict[str, str], body: bytes) -> tuple[int, dict[str, Any] | bytes]:
        del headers
        self.got.append((url, body))
        if self.first:
            return self.first.pop(0), {}
        return 200, b"%PDF-1.7\n% drawn\n%%EOF\n"


@dataclass
class Stack:
    platform: Platform
    pdf: PdfMaker
    documents: str
    files: str

    def call(
        self, tenant: str, method: str, url: str, *, who: str = MAKER, headers: dict[str, str] | None = None, **kw: Any
    ) -> httpx.Response:
        base, audience = (self.files, "files") if url.startswith("/v1/files") else (self.documents, "documents")
        auth = {"Authorization": f"Bearer {_person(who, tenant, audience=audience)}"}
        return httpx.request(method, f"{base}{url}", headers=headers or auth, timeout=30, **kw)

    def made(self, tenant: str, pieces: list[dict[str, Any]], *, title: str = "Loan proposal") -> dict[str, Any]:
        body = {"kind": "document", "title": title, "pieces": pieces}
        r = self.call(tenant, "POST", WRITTEN, json=body)
        assert r.status_code == 201, r.text
        return r.json()["data"]

    def picture(self, tenant: str) -> str:
        """A private picture of the maker's, uploaded as the editor does."""
        body = {"name": "logo.png", "size": len(PNG), "mime": "image/png", "purpose": "written_picture"}
        ticket = self.call(tenant, "POST", "/v1/files/uploads", json=body).json()["data"]
        url = ticket["uploadUrl"]
        url = url if url.startswith("http") else f"{self.files}{url}"
        auth = {"Authorization": f"Bearer {_person(MAKER, tenant, audience='files')}"}
        put = httpx.put(url, content=PNG, headers={**auth, **ticket["headers"]}, timeout=30)
        assert put.status_code == 204, put.text
        done = self.call(tenant, "POST", f"/v1/files/uploads/{ticket['fileId']}/complete")
        assert done.is_success, done.text
        return ticket["fileId"]

    def ended(self, tenant: str, doc: str, job: str) -> dict[str, Any]:
        deadline = time.monotonic() + 30
        while True:
            r = self.call(tenant, "GET", f"/v1/written/{doc}/exports/{job}")
            assert r.status_code == 200, r.text
            found = r.json()["data"]
            if found["status"] not in ("preparing", "checking"):
                return found
            assert time.monotonic() < deadline, found
            time.sleep(0.2)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def _serving(answering: Platform | PdfMaker) -> Generator[str]:
    class Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            headers = {k.lower(): v for k, v in self.headers.items()}
            status, reply = answering.answer(self.path, headers, body)
            content = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_GET = do_POST = do_PUT = _handle  # noqa: N815

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextmanager
def _process(module: str, port: int, env: dict[str, str], log: Path) -> Generator[str]:
    url = f"http://127.0.0.1:{port}"
    with log.open("w") as out:
        proc = subprocess.Popen([sys.executable, "-m", module], env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 60
            while True:
                if proc.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(f"{module} does not serve ({proc.returncode}): {log.read_text()[-1500:]}")
                try:
                    if httpx.get(f"{url}/health", timeout=2).is_success:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.2)
            yield url
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Generator[Stack]:
    root = tmp_path_factory.mktemp("exports")
    database = Settings().database_url
    shell = {k: v for k, v in os.environ.items() if not k.startswith("OPS_")}
    for service in ("files-service", "documents-service"):
        migrated = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=SERVICES / service,
            env=shell | {"OPS_DATABASE_URL": database},
            capture_output=True,
            text=True,
            check=False,
        )
        assert migrated.returncode == 0, migrated.stderr[-1500:]
    (root / "plugins").mkdir()
    platform, pdf = Platform(), PdfMaker()
    files_port, documents_port = _free_port(), _free_port()
    trusted = {s.kid: {"service": name, "x": s.public_jwk()["x"]} for name, s in SIGNERS.items()}

    def env(service: str, edge: str, worker: str) -> dict[str, str]:
        others = ("AGENTS", "DOCUMENTS", "PLATFORM", "PLATFORM_INTERNAL", "TOOLS")
        return shell | {
            "OPS_ENVIRONMENT": "test",
            "OPS_AUTH_MODE": "platform",
            "OPS_DATABASE_URL": database,
            "OPS_SECRETS_KEY": "ab" * 32,
            "OPS_SERVICE_SIGNING_KEY": SIGNERS[service].private_text(),
            "OPS_SERVICE_SIGNING_KID": SIGNERS[service].kid,
            "OPS_SERVICE_PUBLIC_KEYS": json.dumps(trusted),
            "OPS_PLUGINS_DIR": str(root / "plugins"),
            "OPS_BUILTIN_PLUGINS_DIR": str(root / "plugins"),
            "OPS_FILES_DIR": str(root / "files"),
            "OPS_FILES_SCANNING": "eicar",
            # Well over what the small documents here take to draw, well under what the large one takes.
            "OPS_WRITTEN_EXPORT_DRAW_SECONDS": "8",
            "OPS_FILES_PORT": str(files_port),
            "OPS_DOCUMENTS_PORT": str(documents_port),
            **{f"OPS_{name}_URL": edge for name in others},
            "OPS_FILES_URL": f"http://127.0.0.1:{files_port}",
            "OPS_DOCUMENTS_CONVERTER_URL": worker,
        }

    with (
        _serving(platform) as edge,
        _serving(pdf) as worker,
        _process("ops_files", files_port, env("files", edge, worker), root / "files.log") as files_url,
        _process(
            "ops_documents", documents_port, env("documents", edge, worker), root / "documents.log"
        ) as documents_url,
    ):
        yield Stack(platform, pdf, documents_url, files_url)


def _drawn(data: bytes) -> list[Any]:
    """A Word file's body in order: (style, words), ("table", rows), ("picture", its description), ("chart",) and
    ("break",)."""
    document = Document(io.BytesIO(data))
    styles = {s.style_id: s.name for s in cast(Any, document.styles)}
    found: list[Any] = []
    body = cast("Any", document.element).body
    for block in body.iterchildren():
        if block.tag == qn("w:tbl"):
            rows = [
                ["".join(t.text or "" for t in c.iter(qn("w:t"))) for c in r.iter(qn("w:tc"))]
                for r in block.iter(qn("w:tr"))
            ]
            found.append(("table", rows))
        elif block.tag == qn("w:p"):
            if any(e.get(qn("w:type")) == "page" for e in block.iter(qn("w:br"))):
                found.append(("break",))
            elif any(e.tag.endswith("}chart") for e in block.iter()):
                found.append(("chart",))
            elif pictures := [e for e in block.iter() if e.tag.endswith("}docPr")]:
                found.append(("picture", pictures[0].get("descr")))
            else:
                style = block.find(f"{qn('w:pPr')}/{qn('w:pStyle')}")
                words = "".join(t.text or "" for t in block.iter(qn("w:t")))
                found.append((styles[style.get(qn("w:val"))] if style is not None else "Normal", words))
    return found


def test_the_word_file_holds_the_documents_parts_in_order(stack: Stack, tenant: str) -> None:
    logo = stack.picture(tenant)
    doc = stack.made(
        tenant,
        [
            {"kind": "heading", "level": 1, "text": "Loan proposal"},
            {"kind": "text", "text": "For **Alder Street Bakery**, see [our terms](https://bank.test/terms)."},
            {"kind": "list", "ordered": False, "items": ["Ovens", "Fit-out"]},
            {"kind": "table", "columns": ["Term", "Value"], "rows": [["Amount", "480,000"], ["Rate", "7.25%"]]},
            {"kind": "chart", "type": "bar", "categories": ["2025"], "series": [{"name": "Sales", "values": [3]}]},
            {"kind": "image", "fileId": logo, "alt": "Bank logo", "attrs": {"width": 40, "caption": "Our mark"}},
            {"kind": "pageBreak"},
            {"kind": "list", "ordered": True, "items": ["Sign", "Return"]},
        ],
    )
    url = f"/v1/written/{doc['id']}/exports"
    started = stack.call(tenant, "POST", url, json={"format": "docx"})
    assert started.status_code == 202, started.text
    job = started.json()["data"]["exportId"]
    ended = stack.ended(tenant, doc["id"], job)
    assert ended["status"] == "ready", ended
    got = stack.call(tenant, "GET", f"{WRITTEN}/{doc['id']}/exports/{job}/content")
    assert got.status_code == 200, got.text[:200]
    assert _drawn(got.content) == [
        ("Heading 1", "Loan proposal"),
        ("Normal", "For Alder Street Bakery, see our terms."),
        ("List Bullet", "Ovens"),
        ("List Bullet", "Fit-out"),
        ("table", [["Term", "Value"], ["Amount", "480,000"], ["Rate", "7.25%"]]),
        ("Normal", ""),
        ("chart",),
        ("picture", "Bank logo"),
        ("Caption", "Our mark"),
        ("break",),
        ("List Number", "Sign"),
        ("List Number", "Return"),
    ]
    with zipfile.ZipFile(io.BytesIO(got.content)) as z:
        assert z.read("word/media/image1.png") == PNG
        assert "<c:v>Sales</c:v>" in z.read("word/charts/chart1.xml").decode()
        assert "https://bank.test/terms" in z.read("word/_rels/document.xml.rels").decode()


def test_the_same_document_is_also_made_into_slides(stack: Stack, tenant: str) -> None:
    logo = stack.picture(tenant)
    doc = stack.made(
        tenant,
        [
            {"kind": "heading", "level": 1, "text": "Sales"},
            {"kind": "text", "text": "Sales grew each year."},
            {"kind": "chart", "type": "bar", "categories": ["2025"], "series": [{"name": "Sales", "values": [3]}]},
            {"kind": "heading", "level": 1, "text": "The shop"},
            {"kind": "image", "fileId": logo, "alt": "Shop front"},
        ],
        title="Loan: proposal",
    )
    url = f"/v1/written/{doc['id']}/exports"
    started = stack.call(tenant, "POST", url, json={"format": "pptx"})
    assert started.status_code == 202, started.text
    job = started.json()["data"]["exportId"]
    ended = stack.ended(tenant, doc["id"], job)
    assert (ended["status"], ended["format"]) == ("ready", "pptx"), ended
    got = stack.call(tenant, "GET", f"{WRITTEN}/{doc['id']}/exports/{job}/content")
    assert got.status_code == 200, got.text[:200]
    assert "Loan%20proposal.pptx" in got.headers["content-disposition"]
    slides: list[Any] = list(Presentation(io.BytesIO(got.content)).slides)
    assert [s.shapes.title.text_frame.text for s in slides] == ["Loan: proposal", "Sales", "The shop"]
    assert any(shape.has_chart for shape in slides[1].shapes)
    assert slides[1].notes_slide.notes_text_frame.text == "Sales grew each year."
    with zipfile.ZipFile(io.BytesIO(got.content)) as z:
        assert PNG in [z.read(n) for n in z.namelist() if n.startswith("ppt/media/")]


def test_a_deck_is_downloaded_with_its_own_slides(stack: Stack, tenant: str) -> None:
    logo = stack.picture(tenant)
    heading = {"kind": "heading", "level": 1}
    slides = [
        {
            "kind": "slide",
            "layout": "picture",
            "notes": "Point at the door.",
            "elements": [
                {**heading, "slot": "title", "text": "The shop"},
                {"kind": "image", "slot": "picture", "fileId": logo, "alt": "Shop front"},
            ],
        },
        # Made before parts had places: drawn by what it holds.
        {
            "kind": "slide",
            "layout": "content",
            "elements": [{**heading, "text": "Terms"}, {"kind": "text", "text": "7%"}],
        },
    ]
    body = {"kind": "deck", "title": "Offer", "pieces": slides}
    deck = stack.call(tenant, "POST", WRITTEN, json=body).json()["data"]
    url = f"/v1/written/{deck['id']}/exports"
    formats = stack.call(tenant, "GET", url).json()["data"]["formats"]
    assert {x["format"]: x["available"] for x in formats} == {"docx": False, "pptx": True, "pdf": True}
    assert stack.call(tenant, "POST", url, json={"format": "docx"}).json()["error"]["code"] == "format_unavailable"
    job = stack.call(tenant, "POST", url, json={"format": "pptx"}).json()["data"]["exportId"]
    assert stack.ended(tenant, deck["id"], job)["status"] == "ready"
    got = stack.call(tenant, "GET", f"{WRITTEN}/{deck['id']}/exports/{job}/content")
    drawn: list[Any] = list(Presentation(io.BytesIO(got.content)).slides)
    assert [s.shapes.title.text_frame.text for s in drawn] == ["The shop", "Terms"]
    assert drawn[0].notes_slide.notes_text_frame.text == "Point at the door."
    with zipfile.ZipFile(io.BytesIO(got.content)) as z:
        assert PNG in [z.read(n) for n in z.namelist() if n.startswith("ppt/media/")]


def test_a_pdf_is_the_word_file_or_the_slides_as_the_converter_draws_them(stack: Stack, tenant: str) -> None:
    words = [{"kind": "text", "text": "Cash is 18%."}]
    doc = stack.made(tenant, words)["id"]
    slide = {"kind": "slide", "layout": "content", "elements": [{"kind": "heading", "level": 1, "text": "Terms"}]}
    body = {"kind": "deck", "title": "Offer", "pieces": [slide]}
    deck = stack.call(tenant, "POST", WRITTEN, json=body).json()["data"]["id"]

    def pdf(item: str, *first: int) -> dict[str, Any]:
        stack.pdf.first[:], stack.pdf.got[:] = first, []
        started = stack.call(tenant, "POST", f"/v1/written/{item}/exports", json={"format": "pdf"})
        assert started.status_code == 202, started.text
        return stack.ended(tenant, item, started.json()["data"]["exportId"])

    # A busy worker is asked again with the same file.
    made = pdf(doc, 503)
    assert made["status"] == "ready", made
    (url, sent), again = stack.pdf.got
    assert url == "/convert?name=document.docx" and again == (url, sent)
    assert "Cash is 18%." in str(_drawn(sent))
    got = stack.call(tenant, "GET", f"{WRITTEN}/{doc}/exports/{made['exportId']}/content")
    assert got.content.startswith(b"%PDF") and "Loan proposal.pdf" in got.headers["content-disposition"], got.headers

    assert pdf(deck)["status"] == "ready"
    [(url, sent)] = stack.pdf.got
    assert url == "/convert?name=document.pptx" and len(list(Presentation(io.BytesIO(sent)).slides)) == 1

    # A file the worker will not draw is not sent twice.
    for status, code in ((422, "pdf_failed"), (504, "item_too_large")):
        ended = pdf(doc, status)
        assert (ended["status"], ended["error"]["code"], len(stack.pdf.got)) == ("failed", code, 1), ended


def test_the_layouts_say_where_each_part_stands(stack: Stack, tenant: str) -> None:
    found = stack.call(tenant, "GET", "/v1/written/layouts").json()["data"]["data"]
    message = next(x for x in found if x["id"] == "message")
    points = next(x for x in message["slots"] if x["id"] == "points")
    assert len(found) == 10 and points["items"] == 6 and points["kinds"] == ["list"], points


def _row(tenant: str, doc: str, job: str, *, age_s: int = 0, **changed: Any) -> ExportRow:
    at = datetime.now(UTC) - timedelta(seconds=age_s)
    values: dict[str, Any] = {
        "id": f"{job}_{tenant}",
        "team": TEAM,
        "item_id": doc,
        "requested_by": _who(MAKER),
        "requester_email": MAKER,
        "format": "docx",
        "version": 1,
        "status": "preparing",
        "progress": 0,
        "error_code": None,
        "error_message": None,
        "key_hash": job,
        "created_at": at,
        "updated_at": at,
    }
    return ExportRow(**values | changed)


def _stored(tenant: str, rows: list[ExportRow], *, queued: bool) -> None:
    """Rows written as the service keeps them, with their work queued or without."""

    async def go() -> None:
        engine = create_async_engine(Settings().database_url)
        store = ExportsStore(engine)
        with isolation.scope(tenant, TEAM):
            for row in rows:
                if queued:
                    assert await store.create(row, before=row.created_at - timedelta(days=1))
                else:
                    async with store.tx() as c:
                        await c.execute(sa.insert(documents_exports).values(**row.model_dump(), tenant_id=tenant))
        await engine.dispose()

    asyncio.run(go())


def test_only_the_person_who_wrote_it_asks_and_sees_their_downloads(stack: Stack, tenant: str) -> None:
    doc = stack.made(tenant, [{"kind": "text", "text": "Cash is 18%."}])["id"]
    empty = stack.made(tenant, [], title="Blank")["id"]
    url = f"/v1/written/{doc}/exports"
    word = {"format": "docx"}
    stack.platform.tenant = tenant
    service = service_token(
        SIGNERS["tools"], service="tools", audience="documents", tenant_id=tenant, team_id=TEAM, scopes=["files:view"]
    )
    for headers in (
        {"Authorization": f"Bearer {service}"},
        {"Authorization": f"Bearer {service}", "X-Acting-For": _person(MAKER, tenant, audience="documents")},
        {"X-API-Key": "ops_key_1"},
    ):
        refused = stack.call(tenant, "POST", url, json=word, headers=headers)
        assert refused.status_code == 403, refused.text

    def said(r: httpx.Response) -> tuple[int, str]:
        return r.status_code, r.json()["error"]["code"]

    # A person whose role holds no document cell: files-service refuses the item, and its refusal is passed on.
    bare = {"Authorization": f"Bearer {_person(MAKER, tenant, audience='documents', role='bare')}"}
    stack.platform.bare.add(MAKER)
    assert said(stack.call(tenant, "GET", url, headers=bare)) == (403, "role_required")
    stack.platform.bare.clear()
    assert said(stack.call(tenant, "POST", url, json={"format": "xlsx"})) == (422, "format_unavailable")
    blank = stack.call(tenant, "POST", f"/v1/written/{empty}/exports", json=word)
    assert said(blank) == (422, "empty_document")

    keyed = {"Authorization": f"Bearer {_person(MAKER, tenant, audience='documents')}", "Idempotency-Key": "once"}
    first = stack.call(tenant, "POST", url, json=word, headers=keyed).json()["data"]["exportId"]
    again = stack.call(tenant, "POST", url, json=word, headers=keyed)
    assert again.json()["data"]["exportId"] == first, again.text
    other_body = stack.call(tenant, "POST", url, json={"format": "docx", "version": 2}, headers=keyed)
    assert said(other_body) == (409, "conflict")
    # The zone decides the day the file prints, so another zone is another request.
    elsewhere = stack.call(tenant, "POST", url, json={**word, "timeZone": "Asia/Kolkata"}, headers=keyed)
    assert said(elsewhere) == (409, "conflict")
    assert stack.ended(tenant, doc, first)["status"] == "ready"

    # Of two versions: one version has one job being made at a time.
    waiting = [_row(tenant, doc, "older", age_s=600), _row(tenant, doc, "waiting", age_s=300, version=2)]
    _stored(tenant, waiting, queued=False)
    older, newer = waiting[0].id, waiting[1].id
    listed = stack.call(tenant, "GET", url).json()["data"]
    assert [x["exportId"] for x in listed["exports"]] == [first, newer, older], listed
    assert [(f["format"], f["available"]) for f in listed["formats"]] == [
        ("docx", True),
        ("pptx", True),
        ("pdf", True),
    ]
    cancelled = stack.call(tenant, "DELETE", f"{url}/{newer}")
    assert cancelled.json()["data"]["status"] == "cancelled", cancelled.text
    left = stack.call(tenant, "GET", url).json()["data"]["exports"]
    assert [x["exportId"] for x in left] == [first, older], left

    for method, path in (("GET", url), ("GET", f"{url}/{first}"), ("DELETE", f"{url}/{older}")):
        assert said(stack.call(tenant, method, path, who=OTHER)) == (404, "not_found"), path
    assert said(stack.call(tenant, "POST", url, json=word, who=OTHER)) == (404, "not_found")


def test_a_job_that_is_not_the_askers_to_run_ends_with_no_file(stack: Stack, tenant: str) -> None:
    doc = stack.made(tenant, [{"kind": "text", "text": "Cash is 18%."}])["id"]
    gone = "kim@bank.test"
    stack.platform.left.add(gone)
    jobs = [
        # Stored under another person's id than the token for that address carries.
        _row(tenant, doc, "swapped", requested_by=_who(OTHER)),
        _row(tenant, doc, "left", requested_by=_who(gone), requester_email=gone),
        _row(tenant, "fil_00000000000000000000000000000000", "nodoc"),
    ]
    _stored(tenant, jobs, queued=True)
    # A download of the maker's own, so the queue is taken up at once.
    started = stack.call(tenant, "POST", f"/v1/written/{doc}/exports", json={"format": "docx"})
    assert started.status_code == 202, started.text

    async def ends() -> list[tuple[str, str | None]]:
        engine = create_async_engine(Settings().database_url)
        store = ExportsStore(engine)
        deadline = time.monotonic() + 30
        with isolation.scope(tenant, TEAM):
            while True:
                found = [await store.get(job.id) for job in jobs]
                if all(r is not None and r.status != "preparing" for r in found) or time.monotonic() > deadline:
                    break
                await asyncio.sleep(0.2)
        await engine.dispose()
        return [(r.status, r.error_code) for r in found if r is not None]

    assert asyncio.run(ends()) == [("failed", "forbidden"), ("failed", "not_in_team"), ("failed", "forbidden")]
    service = service_token(
        SIGNERS["documents"],
        service="documents",
        audience="files",
        tenant_id=tenant,
        team_id=TEAM,
        scopes=["files:letters"],
    )
    headers = {
        "Authorization": f"Bearer {service}",
        "X-Acting-For": _person(MAKER, tenant, audience="files", act="service:documents"),
    }
    kept = stack.call(tenant, "GET", f"{WRITTEN}/{doc}/exports", headers=headers).json()["data"]["data"]
    assert not {job.id for job in jobs} & {x["exportId"] for x in kept}, kept


def test_a_document_too_large_to_draw_says_so_and_the_service_keeps_answering(stack: Stack, tenant: str) -> None:
    long = {"kind": "list", "ordered": False, "items": ["x"] * 100_000}
    doc = stack.made(tenant, [long])["id"]
    url = f"/v1/written/{doc}/exports"
    started = stack.call(tenant, "POST", url, json={"format": "docx"})
    assert started.status_code == 202, started.text
    job = started.json()["data"]["exportId"]
    again = stack.call(tenant, "POST", url, json={"format": "docx"})
    assert again.json()["data"]["exportId"] == job, again.text
    deadline = time.monotonic() + 40
    while True:
        assert httpx.get(f"{stack.documents}/health", timeout=2).is_success
        found = stack.call(tenant, "GET", f"{url}/{job}").json()["data"]
        if found["status"] != "preparing":
            break
        assert time.monotonic() < deadline, found
        time.sleep(0.2)
    assert (found["status"], found["error"]["code"]) == ("failed", "item_too_large"), found


def test_a_job_whose_worker_is_lost_for_good_is_shown_as_failed(stack: Stack, tenant: str) -> None:
    doc = stack.made(tenant, [{"kind": "text", "text": "Cash is 18%."}])["id"]
    row = _row(tenant, doc, "lost")
    _stored(tenant, [row], queued=False)

    async def given_up() -> None:
        engine = create_async_engine(Settings().database_url)
        async with ExportsStore(engine).tx() as c:
            values = {"tenant_id": tenant, "team": TEAM, "kind": "export", "key": row.id, "status": "failed"}
            counts = {"attempts": 0, "lapses": 6, "generation": 6, "available_at": 0, "created_at": 0}
            await c.execute(sa.insert(documents_jobs).values(**values, **counts))
        await engine.dispose()

    with isolation.scope(tenant, TEAM):
        asyncio.run(given_up())
    found = stack.call(tenant, "GET", f"/v1/written/{doc}/exports/{row.id}").json()["data"]
    assert (found["status"], found["error"]["code"]) == ("failed", "interrupted"), found
    # The row no longer counts as being made, so the same file can be asked for again.
    again = stack.call(tenant, "POST", f"/v1/written/{doc}/exports", json={"format": "docx"})
    assert again.status_code == 202, again.text
    assert again.json()["data"]["exportId"] != row.id
    assert stack.ended(tenant, doc, again.json()["data"]["exportId"])["status"] == "ready"


def test_two_starts_of_one_version_at_once_make_one_job(stack: Stack, tenant: str) -> None:
    """Two presses, or a person and an agent, that both find no job yet: the second is answered with the first's."""
    both = asyncio.Event()
    arrived: list[str] = []

    class Meeting(ExportsStore):
        async def create(self, row: ExportRow, *, before: datetime) -> bool:
            arrived.append(row.id)
            if len(arrived) == 2:
                both.set()
            # A newer job of the same file that failed must not be answered for the one being made.
            later: dict[str, Any] = {"id": f"{row.id}_f", "key_hash": f"{row.id}_f", "status": "failed"}
            later["created_at"] = row.created_at + timedelta(seconds=1)
            assert await super().create(row.model_copy(update=later), before=before)
            await asyncio.wait_for(both.wait(), timeout=10)
            return await super().create(row, before=before)

    class Files:
        async def read_written(self, *_: object, **__: object) -> SimpleNamespace:
            return SimpleNamespace(kind="document", pieces=[{}], version=1)

        async def close_written_version(self, *_: object, **__: object) -> None:
            return None

        async def export_scans(self, *_: object, **__: object) -> dict[str, Any]:
            return {"version": 1, "data": []}

    class Tokens:
        async def token(self, **_: object) -> str:
            return "token"

    async def pump() -> None:
        return None

    who = SimpleNamespace(tenant_id=tenant, team_id=TEAM, sub=_who(MAKER), email=MAKER, kind="person")

    async def go() -> list[str]:
        engine = create_async_engine(Settings().database_url)
        jobs = SimpleNamespace(pump=pump)
        exports = Exports(Meeting(engine), cast(Any, Files()), cast(Any, Tokens), cast(Any, lambda: jobs))
        asked = ExportIn(format="docx")
        with isolation.scope(tenant, TEAM):
            # No converter is set up here.
            with pytest.raises(Unprocessable) as refused:
                await exports.start(cast(Any, who), "fil_raced", ExportIn(format="pdf"), None)
            assert refused.value.code == "format_unavailable"
            made = await asyncio.gather(*(exports.start(cast(Any, who), "fil_raced", asked, None) for _ in range(2)))
        await engine.dispose()
        return [m.export_id for m in made]

    one, two = asyncio.run(go())
    assert one == two and len(set(arrived)) == 2


def test_the_header_and_footer_are_word_s_own_with_its_page_numbers_and_the_logo(stack: Stack, tenant: str) -> None:
    logo = stack.picture(tenant)
    doc = stack.made(tenant, [{"kind": "text", "text": "Dear Ana,"}], title="Offer letter")
    picture = {"kind": "image", "fileId": logo, "widthMm": 25, "alt": "Bank logo"}
    header = {
        "left": [[picture]],
        "center": [],
        "right": [[{"kind": "text", "text": "Harbor **Pine**", "bold": True}], [{"kind": "field", "field": "title"}]],
    }
    page = [{"kind": "text", "text": "Page "}, {"kind": "field", "field": "pageNumber"}]
    page += [{"kind": "text", "text": " of "}, {"kind": "field", "field": "pageCount"}]
    footer = {
        "left": [[{"kind": "field", "field": "version"}]],
        "center": [[{"kind": "field", "field": "date"}]],
        "right": [page],
    }
    op = {"op": "setPage", "page": {"header": header, "footer": footer}}
    body = {"baseRevision": doc["revision"], "ops": [op], "sittingId": "s1"}
    saved = stack.call(tenant, "POST", f"{WRITTEN}/{doc['id']}/edits", json=body)
    assert saved.status_code == 200, saved.text
    url = f"/v1/written/{doc['id']}/exports"
    refused = stack.call(tenant, "POST", url, json={"format": "docx", "timeZone": "Mars/Olympus"})
    assert refused.status_code == 400 and "timeZone" in refused.text, refused.text
    # A zone whose day is not UTC's at this hour: the printed day is the person's.
    zone = "Pacific/Kiritimati" if datetime.now(UTC).hour >= 11 else "Pacific/Pago_Pago"
    body = {"format": "docx", "timeZone": zone}
    job = stack.call(tenant, "POST", url, json=body).json()["data"]["exportId"]
    assert stack.ended(tenant, doc["id"], job)["status"] == "ready"
    got = stack.call(tenant, "GET", f"{WRITTEN}/{doc['id']}/exports/{job}/content")
    section = Document(io.BytesIO(got.content)).sections[0]
    top, bottom = cast("Any", section.header), cast("Any", section.footer)
    cells = top.tables[0].rows[0].cells
    assert [c.text for c in cells] == ["", "", "Harbor **Pine**\nOffer letter"]
    assert [x.get("descr") for x in top._element.iter() if x.tag.endswith("}docPr")] == ["Bank logo"]
    # With no distance said, some readers stand a picture 3 mm in from the margin.
    inline = next(x for x in top._element.iter() if x.tag.endswith("}inline"))
    assert [inline.get(side) for side in ("distT", "distB", "distL", "distR")] == ["0"] * 4
    assert [x.bold for x in cells[2].paragraphs[0].runs if x.text.startswith("Harbor")] == [True]
    fields = [(x.text or "").strip() for x in bottom._element.iter(qn("w:instrText"))]
    assert fields == ["PAGE", "NUMPAGES"]
    today = datetime.now(ZoneInfo(zone))
    said = f"Version 2\t{today.day} {today:%B %Y}\tPage 1 of 1"
    assert [x.text for x in bottom.paragraphs] == [said]
