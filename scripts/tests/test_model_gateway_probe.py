"""`make model-gateway-probe` (deploy/fly/probe_model_gateway.py): the no-spend check, run after a staging deploy,
that the model gateway is on and shut to anyone without a key. It is trusted only if it fails when the gateway is
off, when it answers without a key, and when it exposes an admin route; the stand-in server plays each. No model is
ever called: every request the probe sends is one a real gateway refuses with 401 before it reads an alias."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROBE = Path(__file__).resolve().parents[2] / "deploy" / "fly" / "probe_model_gateway.py"
GATEWAY = ("/api/models/v1/models/chat/completions", "/api/models/v1/models/embeddings")


def serve(mode: str) -> tuple[ThreadingHTTPServer, list[tuple[str, str, str]]]:
    seen: list[tuple[str, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            seen.append((self.command, self.path, self.headers.get("Authorization") or ""))
            gateway = self.path in GATEWAY
            if mode == "open":
                status, body = 200, {"choices": []}
            elif mode == "off" or (not gateway and mode == "good"):
                status, body = 404, {"who": "console"}
            elif mode == "admin open" and not gateway:
                status, body = 200, {"data": {"data": []}}
            else:
                status, body = 401, {"success": False, "error": {"code": "invalid_key"}}
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = _answer  # noqa: N815

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


def probe(mode: str) -> tuple[subprocess.CompletedProcess[str], list[tuple[str, str, str]]]:
    server, seen = serve(mode)
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        done = subprocess.run(
            [sys.executable, str(PROBE), url], capture_output=True, text=True, timeout=60, check=False
        )
    finally:
        server.shutdown()
        server.server_close()
    return done, seen


def test_the_probe_passes_only_a_gateway_that_is_on_refuses_every_keyless_call_and_hides_the_admin_routes() -> None:
    """Fails when the probe reads a gateway that is off (the console's 404), one that answers without a key (200), or
    one that serves an admin route as working; or when it sends a key that could spend."""
    good, seen = probe("good")
    assert good.returncode == 0, good.stdout + good.stderr
    assert {"POST " + p for p in GATEWAY} <= {f"{m} {p}" for m, p, _ in seen}
    assert {auth for _, _, auth in seen} <= {"", "Bearer mk_probe_not_a_key"}, "the probe sent a key that could spend"
    for mode, said in (("off", "not on"), ("open", "without a key"), ("admin open", "admin route")):
        bad, _ = probe(mode)
        assert bad.returncode == 1 and said in bad.stdout + bad.stderr, f"{mode}: {bad.stdout + bad.stderr}"
