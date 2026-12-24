"""Converter worker: Word files and decks in, PDF out. Standard library only; LibreOffice does the drawing.

POST /convert?name=<original file name> with the raw bytes as the body. One conversion at a time: LibreOffice is heavy,
so one request converts and up to OPS_CONVERTER_MAX_WAITING more wait for it. The next is answered 503 with Retry-After
before its body is read, because every request past that point holds its whole upload in memory. Each call gets a
fresh temp folder and its own LibreOffice profile, so a file that crashes soffice leaves nothing behind for the next
one.

GET /health answers as soon as the port is open. GET /health/convert converts a one-paragraph Word file and answers 200
only when LibreOffice drew a PDF, so a missing library, a broken profile folder or a user that cannot run soffice shows
there and not first in a customer's upload.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

MAX_BYTES = 50 * 1024 * 1024
# A drawing past this is refused: a small file can expand into a huge PDF, and documents-service stores what it gets.
MAX_OUT_BYTES = 200 * 1024 * 1024
TIMEOUT_S = int(os.environ.get("OPS_CONVERTER_TIMEOUT_S", "90"))
# A client that stops sending its body is dropped after this long: the handler thread is the only one holding the
# upload, and an open socket with no bytes would otherwise sit there for ever.
READ_TIMEOUT_S = float(os.environ.get("OPS_CONVERTER_READ_TIMEOUT_S", "30"))
# Requests allowed to wait for the conversion lock, beside the one converting. Each holds its upload (up to MAX_BYTES)
# in memory, so this keeps a burst of large files under the container's memory limit.
MAX_WAITING = max(0, int(os.environ.get("OPS_CONVERTER_MAX_WAITING", "2")))
# What a turned-away client is told to wait, in whole seconds. A request is turned away when a conversion (up to
# TIMEOUT_S) and two waiting ones are in front of it, so a shorter wait finds the worker still full; documents-service
# waits no longer than 30 s per ask and asks 3 times, which spans the 60 s between the first and the last.
RETRY_AFTER_S = 30
# After a 503 the client's unsent upload is read and thrown away for at most this long: closing a socket that still has
# unread data resets the connection, and the client then loses the 503 and reports the converter unreachable.
DISCARD_S = 10.0
# Every office and text format documents-service reads is drawn, so the readers see pages whatever was uploaded. Each
# suffix names the bytes it must start with: anything else would be opened by LibreOffice as some other format (plain
# text, at worst), so it is refused first. HTML has no fixed start and is checked for markup only.
ZIP = b"PK\x03\x04"
# Old binary Word files are OLE compound documents, which start with this signature.
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
STARTS = {
    ".docx": ZIP, ".pptx": ZIP, ".xlsx": ZIP, ".odt": ZIP, ".rtf": b"{\\rtf", ".html": b"", ".htm": b"",
    ".doc": OLE,
}  # fmt: skip
SUFFIXES = tuple(STARTS)
# Hidden slides are exported too, so slide N of a deck is page N of the PDF (JSON filter options, LibreOffice 7.4+).
DECK_FILTER = 'pdf:impress_pdf_Export:{"ExportHiddenSlides":{"type":"boolean","value":"true"}}'
WORD_FILTER = "pdf:writer_pdf_Export"
FILTERS = {".pptx": DECK_FILTER, ".xlsx": "pdf:calc_pdf_Export", ".html": "pdf:writer_web_pdf_Export",
           ".htm": "pdf:writer_web_pdf_Export"}  # fmt: skip


# Written into each call's fresh profile, so no macro runs whatever LibreOffice's defaults are.
MACROS_OFF = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting">
<prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting">
<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
</oor:items>
"""


def of_its_format(data: bytes, suffix: str) -> bool:
    if suffix in (".html", ".htm"):
        return b"<" in data[:4096] and b"\x00" not in data[:4096]
    return data.startswith(STARTS[suffix])


_lock = threading.Lock()
# One slot per request past the door: the one converting and those waiting. Taken before the body is read.
_admitted = threading.BoundedSemaphore(1 + MAX_WAITING)


def reap_orphans() -> None:
    """Collects the helper processes soffice leaves behind when its group is killed. A zombie stays until its parent
    waits for it, and at the container's process limit every later conversion fails to start and answers 422.
    Only the converter image makes this server PID 1: there the orphans are re-parented to it and this loop is the
    only thing that waits for them. On the staging machine it is not PID 1. The machine's init is, and the process host
    (deploy/host/ops_host.py) is the entrypoint, so the orphans go to the init, waitpid(-1) here sees none and returns
    at once, and whether that init collects them has not been measured. waitpid(-1) reaches only this server's own
    children, so it never takes another process's exit status. Called while the lock is held, when no other child
    exists."""
    for _ in range(20):
        try:
            if os.waitpid(-1, os.WNOHANG)[0] == 0:
                time.sleep(0.05)
        except ChildProcessError:
            return


def probe_document() -> bytes:
    """The smallest Word file LibreOffice opens: one paragraph, built in memory so the probe reads no file."""
    parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="word/document.xml" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"/></Relationships>'
        ),
        "word/document.xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>health</w:t></w:r></w:p></w:body></w:document>"
        ),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in parts.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def probe() -> tuple[int, str]:
    """Convert the probe document through the same path a request takes: (200, "ok") when LibreOffice drew a PDF,
    (200, "busy") when a conversion is already running, which is LibreOffice working, and (503, why) otherwise. A
    probe never waits for the lock, so it cannot queue behind a real file or hold one while a request waits."""
    if not _lock.acquire(blocking=False):
        return 200, "busy"
    try:
        code, result = convert(probe_document(), ".docx")
    finally:
        _lock.release()
    if code == 200 and isinstance(result, bytes) and result.startswith(b"%PDF"):
        return 200, "ok"
    return 503, str(result) if code != 200 else "the drawing is not a PDF"


def convert(data: bytes, suffix: str) -> tuple[int, bytes | str]:
    """Return (200, pdf bytes), (504, message) on timeout or (422, message) when no PDF came out."""
    work = Path(tempfile.mkdtemp(prefix="convert-"))
    try:
        source = work / f"input{suffix}"
        source.write_bytes(data)
        out = work / "out"
        out.mkdir()
        settings = work / "profile" / "user"
        settings.mkdir(parents=True)
        (settings / "registrymodifications.xcu").write_text(MACROS_OFF)
        cmd = [
            "soffice", "--headless", "--norestore", "--nolockcheck", "--nodefault", "--nofirststartwizard",
            f"-env:UserInstallation=file://{work / 'profile'}",
            "--convert-to", FILTERS.get(suffix, WORD_FILTER),
            "--outdir", str(out), str(source),
        ]  # fmt: skip
        # soffice starts helper processes; its own session lets a timeout kill all of them, not only the first.
        proc = subprocess.Popen(
            cmd, cwd=work, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
        )  # fmt: skip
        try:
            proc.wait(timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return 504, "conversion timed out"
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            reap_orphans()
        pdf = out / "input.pdf"
        if not pdf.is_file() or pdf.stat().st_size == 0:
            return 422, "the file could not be converted"
        if pdf.stat().st_size > MAX_OUT_BYTES:
            return 422, "the drawing is over 200 MB"
        return 200, pdf.read_bytes()
    finally:
        shutil.rmtree(work, ignore_errors=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "converter"
    timeout = READ_TIMEOUT_S  # the socket timeout StreamRequestHandler sets for the request line, headers and body

    def _send(self, code: int, body: bytes, content_type: str, headers: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _text(self, code: int, message: str) -> None:
        self._send(code, json.dumps({"error": message}).encode(), "application/json")

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/health":
            self._send(200, b'{"status":"ok"}', "application/json")
        elif path == "/health/convert":
            # Not the readiness or container probe: those run every half second to 15 s and must answer at once,
            # while this one starts LibreOffice. `ops_host.py --check` reads it, with a timeout for a cold start.
            code, state = probe()
            self._send(code, json.dumps({"status" if code == 200 else "error": state}).encode(), "application/json")
        else:
            self._text(404, "not found")

    def do_POST(self) -> None:
        url = urlparse(self.path)
        if url.path != "/convert":
            return self._text(404, "not found")
        name = (parse_qs(url.query).get("name") or [""])[0].lower()
        suffix = next((s for s in SUFFIXES if name.endswith(s)), None)
        if suffix is None:
            return self._text(415, "only office and text files are converted")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None or not raw_length.isdigit():
            return self._text(411, "Content-Length is required")
        length = int(raw_length)
        if length > MAX_BYTES:
            return self._text(413, "the file is over 50 MB")
        if not _admitted.acquire(blocking=False):
            return self._busy()
        try:
            try:
                data = self.rfile.read(length)
            except TimeoutError:
                self.close_connection = True
                return self._text(408, "the file was not sent in time")
            if not of_its_format(data, suffix):
                return self._text(422, "the file could not be converted")
            with _lock:
                code, result = convert(data, suffix)
            if code == 200:
                assert isinstance(result, bytes)
                self._send(200, result, "application/pdf")
            else:
                self._text(code, str(result))
        finally:
            _admitted.release()

    def _busy(self) -> None:
        """503 with Retry-After before the body is read. The client's unsent upload is then read and dropped, never
        kept, so it receives this answer instead of a reset connection."""
        self.close_connection = True
        self._send(
            503,
            json.dumps({"error": "the converter is busy"}).encode(),
            "application/json",
            {"Retry-After": str(RETRY_AFTER_S), "Connection": "close"},
        )
        try:
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            deadline = time.monotonic() + DISCARD_S
            while (left := deadline - time.monotonic()) > 0:
                self.connection.settimeout(left)
                if not self.connection.recv(65536):
                    return
        except OSError:  # the client went away or stopped sending: nothing is left to read
            pass

    def log_message(self, format: str, *args: object) -> None:
        print(f"{self.address_string()} {format % args}", flush=True)


def main() -> None:
    host = os.environ.get("OPS_CONVERTER_HOST", "127.0.0.1")
    port = int(os.environ.get("OPS_CONVERTER_PORT", "8770"))
    print(f"converter: waiting requests allowed {MAX_WAITING} (OPS_CONVERTER_MAX_WAITING)", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
