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
def running_worker(tmp_path: Path) -> Iterator[Running]:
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


def post_convert(address: tuple[str, int], *, body: bytes | None = None, declared: int = 0) -> tuple[int, str]:
    """One POST /convert on a raw socket: the status and the Retry-After header ('' when there is none). With no `body`
    only the headers are sent, declaring `declared` bytes that never come."""
    length = len(body) if body is not None else declared
    head = f"POST /convert?name=a.docx HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n".encode()
    with socket.create_connection(address, timeout=15) as client:
        client.sendall(head + (body or b""))
        reply = b""
        while chunk := client.recv(65536):
            reply += chunk
    top = reply.partition(b"\r\n\r\n")[0]
    retry = re.search(rb"(?im)^retry-after:\s*(\S+)", top)
    return int(top.split(b" ", 2)[1]), retry.group(1).decode() if retry else ""


def test_twenty_uploads_at_once_get_one_conversion_two_waiting_and_503_for_the_rest_before_their_bodies_are_read(
    tmp_path: Path,
) -> None:
    """The 17 that are turned away declare 50 MB and send none of it. A worker that reads the body before it counts the
    waiting requests holds each of those 50 MB in memory (20 of them end the 1 GiB container) and answers 408 once its
    read gives up; one that counts first answers 503 at once."""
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
        extra = [pool.submit(post_convert, worker.address, declared=MAX_BYTES) for _ in range(17)]
        turned_away = [f.result() for f in extra]
        statuses = Counter(status for status, _ in turned_away)
        assert statuses == {503: 17}, f"expected the 17 extra uploads answered 503 before their bodies, got {statuses}"
        assert all(retry for _, retry in turned_away), f"503 without Retry-After: {turned_away}"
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
