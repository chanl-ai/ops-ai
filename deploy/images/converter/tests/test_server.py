"""The converter's request handling: a client that stops sending its body must not hold the one conversion lock, and a
burst of uploads is turned away at the door instead of being buffered until the container runs out of memory."""

from __future__ import annotations

import importlib.util
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SERVER = Path(__file__).resolve().parents[1] / "server.py"
MAX_BYTES = 50 * 1024 * 1024
# Both spellings are cleared: the card names CONVERTER_MAX_WAITING, the worker's other settings carry the OPS_ prefix.
WAITING_SETTINGS = ("CONVERTER_MAX_WAITING", "OPS_CONVERTER_MAX_WAITING")
# soffice stand-in: holds the conversion until the gate file exists, then writes the PDF the worker looks for.
FAKE_SOFFICE = """#!/bin/sh
echo "$$" >> "$SOFFICE_LOG"
while [ ! -e "$SOFFICE_GATE" ]; do sleep 0.05; done
while [ $# -gt 0 ]; do [ "$1" = --outdir ] && out="$2"; shift; done
printf '%%PDF-1.4 drawn' > "$out/input.pdf"
"""


def load() -> Any:
    spec = importlib.util.spec_from_file_location("converter_server", SERVER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_client_that_stops_sending_is_answered_408_and_dropped() -> None:
    server_module = load()
    server_module.Handler.timeout = 0.3
    httpd = server_module.ThreadingHTTPServer(("127.0.0.1", 0), server_module.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with socket.create_connection(httpd.server_address, timeout=5) as client:
            client.sendall(b"POST /convert?name=a.docx HTTP/1.1\r\nHost: x\r\nContent-Length: 1000\r\n\r\nPK\x03\x04")
            started = time.monotonic()
            reply = client.recv(4096)
            assert reply.startswith(b"HTTP/1.0 408"), reply[:80]
            assert time.monotonic() - started < 3
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_a_helper_left_exited_under_the_server_is_reaped_so_the_process_limit_is_not_used_up() -> None:
    server_module = load()
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    time.sleep(0.1)  # exited, not yet waited for: a zombie
    server_module.reap_orphans()
    try:
        os.waitpid(pid, os.WNOHANG)
        raise AssertionError("the exited child was still waiting to be collected")
    except ChildProcessError:
        pass


class Running:
    """The worker started as its image starts it (server.py, its settings from the environment), with a stand-in for
    soffice, the one outside part, so the request handling, the lock and the settings are the real ones."""

    def __init__(self, address: tuple[str, int], started: Path, gate: Path) -> None:
        self.address, self.started, self.gate = address, started, gate
        self.log: list[str] = []

    def conversions(self) -> int:
        """How many conversions have started: one line per soffice."""
        return len(self.started.read_text().split()) if self.started.exists() else 0


@contextmanager
def running_worker(tmp_path: Path, *, waiting: str | None = None, **settings: str) -> Iterator[Running]:
    """`waiting` is OPS_CONVERTER_MAX_WAITING (unset when None); `settings` are other worker settings."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "soffice").write_text(FAKE_SOFFICE)
    (bin_dir / "soffice").chmod(0o755)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    worker = Running(("127.0.0.1", port), tmp_path / "started", tmp_path / "gate")
    env = {k: v for k, v in os.environ.items() if k not in WAITING_SETTINGS}
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}",
        SOFFICE_LOG=str(worker.started),
        SOFFICE_GATE=str(worker.gate),
        OPS_CONVERTER_HOST="127.0.0.1",
        OPS_CONVERTER_PORT=str(port),
        OPS_CONVERTER_READ_TIMEOUT_S="1",  # a client that sends no body is answered 408 after one second, not 30
        PYTHONUNBUFFERED="1",
    )  # fmt: skip
    if waiting is not None:
        env["OPS_CONVERTER_MAX_WAITING"] = waiting
    env.update(settings)
    proc = subprocess.Popen(
        [sys.executable, str(SERVER)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )

    def collect() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            worker.log.append(line.rstrip())

    threading.Thread(target=collect, daemon=True).start()
    try:
        until = time.monotonic() + 10
        while True:
            try:
                socket.create_connection(worker.address, timeout=0.2).close()
                break
            except OSError:
                if time.monotonic() > until:
                    raise AssertionError(f"the worker did not start: {worker.log}") from None
                time.sleep(0.05)
        yield worker
    finally:
        worker.gate.touch()
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def head_of(length: int) -> bytes:
    return f"POST /convert?name=a.docx HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n".encode()


def answer_of(reply: bytes) -> tuple[int, str]:
    """The status and the Retry-After header ('' when there is none) of a raw reply; 0 when nothing came."""
    top = reply.partition(b"\r\n\r\n")[0]
    retry = re.search(rb"(?im)^retry-after:\s*(\S+)", top)
    return int(top.split(b" ", 2)[1]) if top else 0, retry.group(1).decode() if retry else ""


def post_convert(
    address: tuple[str, int], *, body: bytes | None = None, declared: int = 0, timeout: float = 15
) -> tuple[int, str]:
    """One POST /convert on a raw socket: the status and the Retry-After header ('' when there is none), status 0 when
    nothing came in `timeout` seconds. With no `body` only the headers are sent, declaring `declared` bytes that never
    come."""
    head = head_of(len(body) if body is not None else declared)
    reply = b""
    try:
        with socket.create_connection(address, timeout=timeout) as client:
            client.sendall(head + (body or b""))
            while chunk := client.recv(65536):
                reply += chunk
    except TimeoutError:
        pass
    return answer_of(reply)


def upload_to_a_busy_worker(address: tuple[str, int], size: int) -> tuple[int, str, bool, str]:
    """A client that really sends its whole `size`-byte body to a worker that is full: the status and Retry-After it
    received, whether the answer was in hand with most of the body still unsent, and the error its own sending hit
    ('' when all of it went out). A worker that closes its socket on unread data resets the connection, so the sending
    fails."""
    first = 1024 * 1024
    piece = b"PK\x03\x04" + b"\0" * (64 * 1024 - 4)
    reply = bytearray()
    heard = threading.Event()

    def listen(client: socket.socket) -> None:
        try:
            while chunk := client.recv(65536):
                reply.extend(chunk)
                if b"\r\n\r\n" in reply:
                    heard.set()
        except OSError:
            pass
        heard.set()

    failure, mid_upload, sent, looked = "", False, 0, False
    with socket.create_connection(address, timeout=30) as client:
        threading.Thread(target=listen, args=(client,), daemon=True).start()
        try:
            client.sendall(head_of(size))
            while sent < size:
                if sent >= first and not looked:
                    heard.wait(10)  # the answer is due with all but the first megabyte still unsent
                    mid_upload, looked = b"\r\n\r\n" in reply, True
                n = min(len(piece), size - sent)
                client.sendall(piece[:n])
                sent += n
        except OSError as e:
            failure = f"{type(e).__name__} after {sent} of {size} bytes"
        heard.wait(10)
    status, retry = answer_of(bytes(reply))
    return status, retry, mid_upload, failure


def test_twenty_uploads_at_once_get_one_conversion_two_waiting_and_503_for_the_rest_before_their_bodies_are_read(
    tmp_path: Path,
) -> None:
    """Of the 17 that are turned away, 16 declare 50 MB and send none of it: a worker that reads the body before it
    counts the waiting requests holds each of those 50 MB in memory (20 of them end the 1 GiB container) and answers
    408 once its read gives up; one that counts first answers 503 at once. The 17th sends its whole 50 MB and must
    still be handed the 503: a worker that closes on the unread body resets the connection, and the caller then sees
    the converter as unreachable and reads the file as text only."""
    small = b"PK\x03\x04" + b"\0" * 64
    # The pool is the outer one: a failed assert stops the worker (and opens its gate) before the pool waits on clients.
    with ThreadPoolExecutor(20) as pool, running_worker(tmp_path) as worker:
        first = pool.submit(post_convert, worker.address, body=small)
        until = time.monotonic() + 10
        while worker.conversions() < 1 and time.monotonic() < until:
            time.sleep(0.05)
        assert worker.conversions() == 1, "the first upload never reached its conversion"
        waiting = [pool.submit(post_convert, worker.address, body=small) for _ in range(2)]
        time.sleep(0.5)  # the two are at the door before the rest arrive
        extra = [pool.submit(post_convert, worker.address, declared=MAX_BYTES) for _ in range(16)]
        whole = pool.submit(upload_to_a_busy_worker, worker.address, MAX_BYTES)
        turned_away = [f.result() for f in extra]
        status, retry, mid_upload, failure = whole.result()
        turned_away.append((status, retry))
        statuses = Counter(status for status, _ in turned_away)
        assert statuses == {503: 17}, f"expected the 17 extra uploads answered 503 before their bodies, got {statuses}"
        assert all(retry.isdigit() for _, retry in turned_away), f"503 without Retry-After in seconds: {turned_away}"
        assert (mid_upload, failure) == (True, ""), (
            f"the client sending the whole body was not handed the 503 mid-upload: answered mid-upload {mid_upload}, "
            f"its sending ended with {failure or 'no error'}"
        )
        assert worker.conversions() == 1, "a second conversion started beside the first"
        worker.gate.touch()
        assert [f.result()[0] for f in (first, *waiting)] == [200, 200, 200], "the waiting two are served in turn"
        assert worker.conversions() == 3


def test_the_waiting_limit_is_two_when_unset_and_the_start_up_log_says_so(tmp_path: Path) -> None:
    said = re.compile(r"(?i)waiting\D{0,40}\b2\b")
    with running_worker(tmp_path) as worker:
        until = time.monotonic() + 5
        while not any(said.search(line) for line in worker.log) and time.monotonic() < until:
            time.sleep(0.05)
        assert any(said.search(line) for line in worker.log), (
            f"no start-up line gives the waiting limit as 2: {worker.log}"
        )


def first_answer_not_busy(address: tuple[str, int], **upload: Any) -> int:
    """The status of an upload, asked again for up to 2 s while the answer is 503. A slot is freed just after the answer
    that used it is sent, so an upload straight behind it may meet the old holder for a moment; a slot that is never
    freed stays 503."""
    until = time.monotonic() + 2
    status = post_convert(address, **upload)[0]
    while status == 503 and time.monotonic() < until:
        time.sleep(0.05)
        status = post_convert(address, **upload)[0]
    return status


def test_with_no_waiting_allowed_every_way_out_of_a_request_frees_its_slot(tmp_path: Path) -> None:
    """With OPS_CONVERTER_MAX_WAITING=0 the worker holds one request, so a slot that a way out forgets to free turns
    away every upload after it. The setting itself is proved by the last step: with one conversion running the next
    upload gets 503 at once, where a worker that ignored the setting (and let two wait) would hold it."""
    small = b"PK\x03\x04" + b"\0" * 64
    plain_text = b"this is not a zip file"
    work, away = tmp_path / "work", tmp_path / "away"
    work.mkdir()
    with (
        ThreadPoolExecutor(1) as pool,
        running_worker(tmp_path, waiting="0", OPS_CONVERTER_TIMEOUT_S="2", TMPDIR=str(work)) as worker,
    ):
        worker.gate.touch()
        address = worker.address
        # Each upload meets a free slot, whichever way the one before it ended.
        ways_out = {
            "not a zip, four times": [first_answer_not_busy(address, body=plain_text) for _ in range(4)],
            "body stalls": first_answer_not_busy(address, declared=1000),
        }
        with socket.create_connection(address, timeout=5) as gone:
            gone.sendall(head_of(1000) + b"PK\x03\x04")  # the client leaves with 996 bytes still to come
        ways_out["after a client that left"] = first_answer_not_busy(address, body=plain_text)
        ways_out["converted"] = first_answer_not_busy(address, body=small)
        # An error nothing handles: the folder the worker converts in is gone, so the request ends with no answer.
        work.rename(away)
        ways_out["an error nothing handles"] = first_answer_not_busy(address, body=small)
        away.rename(work)
        ways_out["after the error"] = first_answer_not_busy(address, body=small)
        worker.gate.unlink()  # from here soffice never finishes
        ways_out["conversion times out"] = first_answer_not_busy(address, body=small)
        ways_out["after the timeout"] = first_answer_not_busy(address, body=plain_text)
        assert ways_out == {
            "not a zip, four times": [422, 422, 422, 422],
            "body stalls": 408,
            "after a client that left": 422,
            "converted": 200,
            "an error nothing handles": 0,
            "after the error": 200,
            "conversion times out": 504,
            "after the timeout": 422,
        }, ways_out
        converting = worker.conversions()
        holder = pool.submit(post_convert, address, body=small)
        until = time.monotonic() + 10
        while worker.conversions() == converting and time.monotonic() < until:
            time.sleep(0.05)
        refused = post_convert(address, body=small, timeout=1.5)
        worker.gate.touch()
        assert (refused[0], refused[1].isdigit()) == (503, True), f"the upload behind one conversion got {refused}"
        assert holder.result()[0] == 200 and first_answer_not_busy(address, body=small) == 200


def convert_named(address: tuple[str, int], name: str, body: bytes) -> int:
    head = f"POST /convert?name={name} HTTP/1.1\r\nHost: x\r\nContent-Length: {len(body)}\r\n\r\n".encode()
    reply = b""
    with socket.create_connection(address, timeout=15) as client:
        client.sendall(head + body)
        while chunk := client.recv(65536):
            reply += chunk
    return answer_of(reply)[0]


def test_every_office_and_text_format_is_drawn_and_bytes_not_of_their_format_are_refused(tmp_path: Path) -> None:
    """Every upload is read as pages (decided 2026-12-12), so OpenDocument, RTF, spreadsheets and HTML are drawn as
    well as Word files and decks; bytes that are not the named format are still refused before LibreOffice opens
    them, as a zip check refused them for the two zip formats."""
    with running_worker(tmp_path) as worker:
        worker.gate.touch()
        zipped = b"PK\x03\x04 a zip"
        ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 an old Word file"
        drawn = {
            name: convert_named(worker.address, name, body)
            for name, body in (
                ("claim.odt", zipped), ("budget.xlsx", zipped), ("contract.rtf", b"{\\rtf1 a contract}"),
                ("invoice.html", b"<!doctype html><p>An invoice</p>"), ("Card-Decline.DOC", ole),
            )
        }  # fmt: skip
        assert drawn == {
            "claim.odt": 200, "budget.xlsx": 200, "contract.rtf": 200, "invoice.html": 200, "Card-Decline.DOC": 200,
        }, drawn  # fmt: skip
        assert convert_named(worker.address, "contract.rtf", zipped) == 422
        assert convert_named(worker.address, "intake.doc", zipped) == 422
        assert convert_named(worker.address, "claim.odt", b"{\\rtf1 not a zip}") == 422
