"""The proxy's model gateway route, by failure mode, against the real Caddyfile run by a real Caddy with stand-in
upstreams for models-service and the console: a route that is open on every install, a caller who picks the account
its calls are charged to, and a way from the two OpenAI routes to the admin routes (keys, call log, admit).

The setting reaches Caddy the way it does on the machine: OPS_GATEWAY_ACCOUNT is read by deploy/fly/env.sh, which names
the route file for Caddy; no test sets the file's variable itself."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
CADDYFILE = ROOT / "deploy" / "fly" / "Caddyfile"
CHAT = "/api/models/v1/models/chat/completions"
EMBEDDINGS = "/api/models/v1/models/embeddings"
CALLER_SET = {
    "X-Budget-Id": "someone-elses-budget",
    "X-Run-Spend-Cap": "1000000",
    "X-Replay-Key": "replay-me",
    "X-Data-Sensitivity": "restricted",
    "X-Call-Purpose": "free-text",
    "X-Run-Id": "run-1",
    "X-Step-Id": "step-1",
    "X-Request-Hash": "hash-1",
}


@pytest.fixture(autouse=True)
def caddy_is_installed() -> None:
    """The route is proved by a real Caddy, so a machine without one fails here: a skip would let a CI job that lacks
    Caddy report green with nothing checked (make/checks.mk `gateway-route`; CI installs the image's pin)."""
    if shutil.which("caddy") is None:
        pytest.fail("caddy is not on PATH; install the version deploy/fly/Dockerfile pins (caddy-image)")


class Upstream:
    """Answers every request with its own name and keeps what it was sent."""

    def __init__(self, name: str, status: int) -> None:
        self.seen: list[dict[str, Any]] = []
        seen = self.seen

        class Handler(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                seen.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": {k: self.headers.get_all(k) for k in self.headers},
                        "body": body,
                    }
                )
                payload = json.dumps({"who": name}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_DELETE = _answer  # noqa: N815

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def machine_env(account: str | None) -> dict[str, str]:
    """The variables the machine gives Caddy: what deploy/fly/env.sh exports for a given OPS_GATEWAY_ACCOUNT, with the
    image's /app mapped to this checkout."""
    base = {k: v for k, v in os.environ.items() if not k.startswith("OPS_") and k != "DATABASE_URL"}
    if account is not None:
        base["OPS_GATEWAY_ACCOUNT"] = account
    done = subprocess.run(
        ["sh", "-c", f". {ROOT}/deploy/fly/env.sh; env"], env=base, capture_output=True, text=True, check=True
    )
    wanted = ("OPS_PROXY_GATEWAY_ROUTES", "OPS_GATEWAY_ACCOUNT")
    got = dict(line.split("=", 1) for line in done.stdout.splitlines() if line.partition("=")[0] in wanted)
    return {k: v.replace("/app/", f"{ROOT}/", 1) for k, v in got.items()}


@contextmanager
def proxy(account: str | None, tmp_path: Path) -> Iterator[tuple[int, Upstream, Upstream]]:
    models, console = Upstream("models", 200), Upstream("console", 404)
    port = free_port()
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("OPS_")},
        **machine_env(account),
        "OPS_PUBLIC_PORT": str(port),
        "OPS_UPSTREAM_MODELS": f"127.0.0.1:{models.port}",
        "OPS_UPSTREAM_CONSOLE": f"127.0.0.1:{console.port}",
    }
    log = (tmp_path / "caddy.log").open("w")
    caddy = subprocess.Popen(
        ["caddy", "run", "--config", str(CADDYFILE), "--adapter", "caddyfile"], env=env, stdout=log, stderr=log
    )
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            if caddy.poll() is not None:
                pytest.fail(f"caddy stopped: {(tmp_path / 'caddy.log').read_text()[-600:]}")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("caddy did not listen in 20 seconds")
        yield port, models, console
    finally:
        caddy.terminate()
        caddy.wait(timeout=10)
        log.close()
        models.close()
        console.close()


def send(port: int, path: str, headers: list[tuple[str, str]] | None = None, method: str = "POST") -> str:
    """The raw path goes out as written, so a `..` or an encoded dot reaches Caddy as an attacker would send it. Returns
    which upstream answered."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest(method, path, skip_accept_encoding=True)
    body = b'{"model":"default","messages":[]}'
    for name, value in [("Content-Type", "application/json"), ("Content-Length", str(len(body))), *(headers or [])]:
        conn.putheader(name, value)
    conn.endheaders(body)
    answer = conn.getresponse()
    who = json.loads(answer.read())["who"]
    conn.close()
    return who


@pytest.mark.parametrize("account", [None, ""], ids=["unset", "empty"])
def test_the_gateway_routes_are_closed_until_an_account_is_named(tmp_path: Path, account: str | None) -> None:
    """Fails when the two OpenAI routes reach models-service on an install that never named the gateway account."""
    with proxy(account, tmp_path) as (port, models, console):
        assert send(port, CHAT) == "console", "chat completions reached models, not the console"
        assert send(port, EMBEDDINGS) == "console", "embeddings reached models, not the console"
        assert models.seen == [] and len(console.seen) == 2


def test_the_two_openai_routes_reach_models_with_the_pinned_account_and_nothing_the_caller_set(tmp_path: Path) -> None:
    """Fails when a caller's own X-Tenant-Id (or a second one beside it) is charged instead of the pinned account, or
    one of the headers that change what a call may spend or see reaches the gate."""
    with proxy("pinned-account", tmp_path) as (port, models, console):
        spoof = [("X-Tenant-Id", "someone-elses-account"), ("X-Tenant-Id", "and-another")]
        key = ("Authorization", "Bearer mk_stand_in_key")
        for path, upstream in ((CHAT, "/v1/models/chat/completions"), (EMBEDDINGS, "/v1/models/embeddings")):
            before = len(models.seen)
            assert send(port, path, [key, *spoof, *CALLER_SET.items()]) == "models", f"{path} reached the console"
            got = models.seen[before]
            assert got["path"] == upstream, got["path"]
            assert got["headers"]["X-Tenant-Id"] == ["pinned-account"], got["headers"]["X-Tenant-Id"]
            assert got["headers"]["Authorization"] == ["Bearer mk_stand_in_key"], "the key must reach models-service"
            leaked = sorted(name for name in CALLER_SET if name in got["headers"])
            assert not leaked, f"caller-set headers reached models-service: {leaked}"
        assert console.seen == []


def test_the_gateway_opens_no_other_models_route(tmp_path: Path) -> None:
    """Fails when naming the gateway account also opens the admin routes (keys, call log, admit, budgets, replays,
    the chat model) or a look-alike of a gateway path (trailing slash, dot segments, encoded dots, another case)."""
    with proxy("pinned-account", tmp_path) as (port, models, _console):
        closed = [
            "/api/models/v1/models/keys",
            "/api/models/v1/models/keys/outside:x/rotate",
            "/api/models/v1/models/calls",
            "/api/models/v1/models/admit",
            "/api/models/v1/models/chat-model",
            "/api/models/v1/models/budgets",
            "/api/models/v1/models/replays",
            "/api/models/v1/models/chat/completions/",
            "/api/models/v1/models/chat/completions/../keys",
            "/api/models/v1/models/chat/completions/%2e%2e/keys",
            "/api/models/v1/models/chat/completions%2f..%2fkeys",
            "/api/models/v1/models/chat/completionsx",
            "/api/models/v1/chat/completions",
        ]
        got = {path: send(port, path, method="GET") for path in closed}
        assert got == dict.fromkeys(closed, "console"), got
        assert models.seen == [], [s["path"] for s in models.seen]
