"""The key reach recording (scripts/key_reach_probe.py) and the one route loader it shares with the isolation probe,
by failure mode: a key shape left out (the agent pin), so the next PR has no row to reproduce; a status misread as
allow or deny, or a deny whose error code is lost; the recording run against an install that is not a throwaway
stack; and the widened loader changing what the isolation probe calls, or still missing write methods and the models
and runner services.

Names the tests fix: `SHAPES` (each with `.scopes` and `.pin`, None or a target kind), `key_body(shape, target_id)`
(the body POST /v1/settings/api-keys takes), `call(client, method, path)` (an outcome with `.outcome`, one of allow,
deny or undecided, and `.code`), `main(argv)`, and `routes(service, methods=..., skip=...)` whose items carry
`.method`, `.path`, `.params` and `.required`."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

from ops_platform.api.schemas import ApiKeyIn

ROOT = Path(__file__).resolve().parents[2]


def load(name: str) -> ModuleType:
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader, f"{path} is missing"
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_the_eight_key_shapes_are_read_or_read_and_write_times_no_pin_agent_workflow_and_mcp_link() -> None:
    probe = load("key_reach_probe")
    made = set()
    for shape in probe.SHAPES:
        body = ApiKeyIn.model_validate(probe.key_body(shape, "tgt_1"))
        made.add((tuple(sorted(body.scopes)), body.target.kind if body.target else None))
    pins = (None, "agent", "workflow", "mcp_link")
    assert made == {(scopes, pin) for scopes in (("read",), ("read", "write")) for pin in pins}
    assert len(probe.SHAPES) == 8


def test_each_status_class_is_recorded_as_allow_deny_or_undecided_with_the_refusal_code_kept() -> None:
    probe = load("key_reach_probe")
    answers: dict[str, tuple[int, dict[str, Any]]] = {
        "/ok": (200, {"data": {}}),
        "/made": (201, {"data": {}}),
        "/gone": (204, {}),
        "/signin": (401, {"error": {"code": "unauthorized"}}),
        "/key": (403, {"error": {"code": "api_key_refused"}}),
        "/team": (403, {"error": {"code": "team_forbidden"}}),
        "/scope": (403, {"error": {"code": "scope_required"}}),
        "/bad": (400, {"error": {"code": "validation_failed"}}),
        "/missing": (404, {"error": {"code": "not_found"}}),
        "/taken": (409, {"error": {"code": "conflict"}}),
        "/shape": (422, {"error": {"code": "validation_failed"}}),
        "/slow": (429, {"error": {"code": "rate_limited"}}),
        "/broken": (500, {"error": {"code": "internal"}}),
        "/down": (503, {"error": {"code": "unavailable"}}),
    }

    class Heartbeats(httpx.SyncByteStream):
        """An event stream that never ends, as GET /v1/events: each heartbeat resets a read timeout."""

        def __iter__(self) -> Any:
            for _ in range(1000):
                yield b": heartbeat\n\n"
            raise AssertionError("the probe read an event stream to its end, which never comes")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/hangs":
            raise httpx.ReadTimeout("no answer", request=request)
        if request.url.path == "/events":
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Heartbeats())
        status, body = answers[request.url.path]
        return httpx.Response(status, json=body) if status != 204 else httpx.Response(204)

    with httpx.Client(transport=httpx.MockTransport(handler), base_url="http://stack") as client:
        got = {path: probe.call(client, "GET", path) for path in [*answers, "/hangs", "/events"]}
    outcome = {path: o.outcome for path, o in got.items()}
    assert {p for p, o in outcome.items() if o == "allow"} == {"/ok", "/made", "/gone", "/events"}
    assert {p for p, o in outcome.items() if o == "deny"} == {"/signin", "/key", "/team", "/scope"}
    undecided = {"/bad", "/missing", "/taken", "/shape", "/slow", "/broken", "/down", "/hangs"}
    assert {p for p, o in outcome.items() if o == "undecided"} == undecided
    codes = {got[p].code for p in ("/key", "/team", "/scope")}
    assert codes == {"api_key_refused", "team_forbidden", "scope_required"}


def test_the_recording_refuses_an_install_that_is_not_a_throwaway_stack(monkeypatch: pytest.MonkeyPatch) -> None:
    probe = load("key_reach_probe")
    sent: list[str] = []

    def no_send(self: httpx.Client, request: httpx.Request, **_: Any) -> httpx.Response:
        sent.append(str(request.url))
        raise AssertionError("the probe called a real install")

    monkeypatch.setattr(httpx.Client, "send", no_send)
    try:
        status = probe.main(["--origin", "https://ops.harborpine.example"])
    except SystemExit as e:
        status = e.code
    assert status not in (0, None) and sent == []


def test_the_widened_loader_keeps_the_isolation_probes_routes_and_reads_every_method_of_models_and_runner() -> None:
    iso = load("team_isolation_probe")
    every = ("GET", "POST", "PUT", "PATCH", "DELETE")
    for service in ("models", "runner"):
        doc = json.loads((ROOT / "services" / f"{service}-service" / "openapi.json").read_text())
        documented = {(m.upper(), p) for p, ops in doc["paths"].items() for m in ops if m.upper() in every}
        wide = iso.routes(service, methods=every, skip=None)
        assert {(r.method, r.path) for r in wide} == documented
        assert any(r.method != "GET" for r in wide), service
    # The defaults give the isolation probe exactly what it read before: GET only, its skip list, the chat routes.
    for service in iso.SERVICES:
        doc = json.loads((ROOT / "services" / f"{service}-service" / "openapi.json").read_text())
        before = {
            (p, tuple(re.findall(r"{([^}]+)}", p)))
            for p, ops in doc["paths"].items()
            if "get" in ops and not iso.NOT_TEAM_DATA.search(p)
        } | {(p, tuple(re.findall(r"{([^}]+)}", p))) for p in iso.EXTRA_GETS.get(service, [])}
        now = iso.routes(service)
        assert {(r.path, tuple(r.params)) for r in now} == before and {r.method for r in now} == {"GET"}
