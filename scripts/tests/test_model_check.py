"""`scripts/model_check.py` names every alias and connection of a local stack that calls somewhere else than this
machine. The stack's platform sign-in and models-service are stood in by one small HTTP server; nothing leaves it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Generator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/model_check.py"


def connection(name: str, base: str | None, kind: str = "openai-compatible") -> dict[str, Any]:
    return {"id": f"prov_{name}", "name": name, "type": kind, "baseUrl": base}


def alias(name: str, on: str) -> dict[str, Any]:
    return {"name": name, "providerId": f"prov_{on}", "modelId": f"model-of-{name}"}


class Stack:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self.providers: list[dict[str, Any]] = []
        self.aliases: list[dict[str, Any]] = []
        self.status = 200
        self.shared: dict[str, Any] | None = None
        self.broken = False
        stack = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, body: Any, status: int = 200) -> None:
                raw = json.dumps({"data": body}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                self.reply({"token": "t", "principal": {"teamId": "team_ops"}})

            def do_GET(self) -> None:
                url = urlsplit(self.path)
                if url.path == "/v1/models/providers/shared" and stack.shared and stack.status == 200:
                    self.reply(stack.shared)
                    return
                rows = {"/v1/models/providers": stack.providers, "/v1/models/aliases": stack.aliases}.get(url.path)
                if stack.broken:
                    self.reply(None)
                    return
                if rows is None or stack.status != 200:
                    self.reply({}, 404 if stack.status == 200 else stack.status)
                    return
                # Two to a page, so a reader that stops at the first page misses rows.
                page = int(parse_qs(url.query).get("page", ["1"])[0])
                self.reply({"data": rows[2 * page - 2 : 2 * page], "pagination": {"hasNext": len(rows) > 2 * page}})

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def env(self) -> dict[str, str]:
        kept = {k: v for k, v in os.environ.items() if not k.startswith(("OPS_", "STACK_", "MAKE", "MFLAGS"))}
        kept.pop("PYTEST_CURRENT_TEST", None)
        return kept | {"OPS_MODELS_URL": self.url, "OPS_PLATFORM_URL": self.url, "OPS_RUN_DIR": str(self.run_dir)}

    def check(self, *args: str) -> tuple[int, str]:
        done = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            env=self.env(),
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        return done.returncode, done.stdout + done.stderr


@pytest.fixture
def stack(tmp_path: Path) -> Generator[Stack]:
    (tmp_path / "dev-admin.env").write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=a@example.test\n")
    made = Stack(tmp_path)
    yield made
    made.server.shutdown()


def test_every_alias_and_connection_that_is_not_on_this_machine_is_named(stack: Stack) -> None:
    stack.providers = [
        connection("here", "http://127.0.0.1:8746/v1"),
        connection("host", "http://host.docker.internal:11434/v1"),
        connection("scripted", None, "scripted"),
        connection("away", "https://user:made-up-word@api.example.test:8443/v1?key=made-up-word"),
        connection("lan", "http://10.0.0.7/v1"),
        connection("own-address", None, "anthropic"),
    ]
    stack.aliases = [
        alias("a-here", "here"),
        alias("a-host", "host"),
        alias("a-scripted", "scripted"),
        alias("a-away", "away"),
    ]
    code, out = stack.check()
    assert code == 1, out
    # As `make up` runs it: the same lines, and never a failure.
    assert stack.check("--warn") == (0, out)
    assert "alias a-away calls https://api.example.test:8443, not on this machine" in out, out
    assert "calls may be paid" in out and "made-up-word" not in out, out
    for name in ("lan", "own-address"):
        assert f"connection {name}" in out, out
    assert not [
        n for n in ("a-here", "alias a-host", "a-scripted", "connection here", "connection scripted") if n in out
    ], out
    # On this machine, and not the stack's fake.
    assert "aliases not on the fake model: a-host, a-away" in out, out
    stack.providers, stack.aliases = stack.providers[:3], stack.aliases[:3]
    code, out = stack.check()
    assert (code, "every alias is on this machine (3 aliases, 3 connections)" in out) == (0, True), out


def test_health_warns_and_keeps_its_own_result(stack: Stack) -> None:
    stack.providers, stack.aliases = [connection("away", "https://api.example.test/v1")], [alias("default", "away")]
    command = ["make", "--no-print-directory", "health", f"OPS_MODELS_URL={stack.url}"]
    command += [f"OPS_PLATFORM_URL={stack.url}", f"OPS_RUN_DIR={stack.run_dir}"]
    for probe, passes in (("true", True), ("false", False)):
        done = subprocess.run(
            [*command, f"STACK={probe}"],
            cwd=ROOT,
            env=stack.env(),
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        assert (done.returncode == 0) is passes, done.stdout + done.stderr
        assert "not on this machine" in done.stdout, done.stdout + done.stderr


@pytest.mark.parametrize("why", ["refused", "unseen", "hidden", "second-shared", "broken", "odd-address"])
def test_a_check_that_could_not_read_never_says_all_is_local(stack: Stack, why: str) -> None:
    # `hidden`: the install's shared default, whose address an account that is not the Owner is not sent.
    stack.aliases = [alias("default", "not-listed") | ({"shared": True} if why == "hidden" else {})]
    if why == "hidden":
        stack.aliases[0]["providerId"] = "prov_install_default"
    # A second shared connection is not the shared default, whose address says nothing about it.
    if why == "second-shared":
        stack.aliases = [alias("assistant", "second") | {"shared": True}]
        stack.shared = {"baseUrl": "http://127.0.0.1:8746/v1"}
    # A password holding a character no address takes: the error from splitting it quotes the address.
    if why == "odd-address":
        stack.providers = [connection("odd", "http://user:made-up\u2100word@host.example.test/v1")]
    stack.broken = why == "broken"
    stack.status = 403 if why == "refused" else 200
    code, out = stack.check()
    assert code == 2, out
    assert "could not read" in out and "every alias" not in out and "made-up" not in out, out
    assert ("only the workspace Owner is shown" in out) is (why == "hidden"), out
