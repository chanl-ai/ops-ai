"""The converter's request handling: a client that stops sending its body must not hold the one conversion lock."""

from __future__ import annotations

import importlib.util
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any

SERVER = Path(__file__).resolve().parents[1] / "server.py"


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
