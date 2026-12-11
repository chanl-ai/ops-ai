"""deploy/fly/check_model_keys.py against a fake models-service, by failure mode: a key the service does not know
(what a rebuilt database leaves behind) must fail naming the secret and the command that repairs it, a key the
service knows must pass without a provider call, and no secret value may ever reach the output."""

from __future__ import annotations

import importlib.util
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "fly" / "check_model_keys.py"
# What models-service answers a chat call that sends no X-Tenant-Id (app.py open_gate): the key is looked up first.
ANSWERS = {
    "mk_known_secret": (400, "tenant_required"),
    "mk_spent_secret": (429, "key_budget_exhausted"),
}


def load() -> Any:
    spec = importlib.util.spec_from_file_location("check_model_keys_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def models_service() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    seen: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen.append({"path": self.path, "tenant": self.headers.get("X-Tenant-Id")})
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            secret = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
            status, code = ANSWERS.get(secret, (401, "invalid_key"))
            body = json.dumps({"success": False, "error": {"code": code, "message": "m", "status": status}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        server.shutdown()


@pytest.mark.parametrize(
    ("secret", "passes", "says"),
    [
        ("mk_known_secret", True, "ok model key OPS_MODELS_KEY_AGENTS"),
        ("mk_unknown_secret", False, "make stg-model-keys"),
        ("mk_spent_secret", False, "429 key_budget_exhausted"),
        (None, False, "is not set"),
    ],
)
def test_each_answer_of_models_service_is_judged_and_names_the_secret(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    models_service: tuple[str, list[dict[str, Any]]],
    *,
    secret: str | None,
    passes: bool,
    says: str,
) -> None:
    """Fails when an unknown key passes, a known one fails, or the output leaves out which secret is wrong."""
    url, seen = models_service
    if secret is None:
        monkeypatch.delenv("OPS_MODELS_KEY_AGENTS", raising=False)
    else:
        monkeypatch.setenv("OPS_MODELS_KEY_AGENTS", secret)
    code = load().main(["--url", url, "OPS_MODELS_KEY_AGENTS"])
    out = capsys.readouterr().out
    assert (code == 0) is passes, out
    assert says in out and "OPS_MODELS_KEY_AGENTS" in out, out
    assert "mk_" not in out, "a secret value reached the output"
    # No account named: the call is refused before any alias or provider is read, so it spends nothing.
    assert all(r["tenant"] is None for r in seen)


def test_one_bad_key_fails_the_run_and_the_good_ones_still_report(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    models_service: tuple[str, list[dict[str, Any]]],
) -> None:
    url, _ = models_service
    monkeypatch.setenv("OPS_MODELS_KEY_AGENTS", "mk_known_secret")
    monkeypatch.setenv("OPS_MODELS_KEY_DOCUMENTS", "mk_unknown_secret")
    code = load().main(["--url", url, "OPS_MODELS_KEY_AGENTS", "OPS_MODELS_KEY_DOCUMENTS"])
    out = capsys.readouterr().out
    assert code == 1
    assert "ok model key OPS_MODELS_KEY_AGENTS" in out and "FAIL model key OPS_MODELS_KEY_DOCUMENTS" in out, out
