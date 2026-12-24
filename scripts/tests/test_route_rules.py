"""The route inventory (scripts/route_rules.py), by failure mode: a service, a method or a route served outside the
committed OpenAPI (sign-in, /v1/me, event streams, the chat routes) is left out, so a route reaches keys unseen; and a
route that declares no rule, or checks only inside its handler, is not counted as undeclared, so the shrink-only
baseline never turns red when one is added.

Rule names a row carries: `reader_of:<area>`, `principal` (CurrentPrincipal), `caller` (CurrentCaller), `service`
(CurrentService), `public`, `people_only`, `undeclared`. `--json` prints every row as
`{"service", "method", "path", "rule"}`; a baseline line is `<service> <METHOD> <path>`."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

from fastapi import Depends, FastAPI, Request, WebSocket

from ops_access.reads import reader_of
from ops_identity import CurrentPrincipal, CurrentService

ROOT = Path(__file__).resolve().parents[2]
SERVICES = ("agents", "tools", "kb", "files", "documents", "platform", "models", "runner")
RULES = {"principal", "caller", "service", "widget", "public", "people_only", "undeclared"}
METHODS = ("get", "post", "put", "patch", "delete")


def route_rules() -> ModuleType:
    path = ROOT / "scripts/route_rules.py"
    spec = importlib.util.spec_from_file_location("route_rules", path)
    assert spec and spec.loader, f"{path} is missing"
    mod = importlib.util.module_from_spec(spec)
    sys.modules["route_rules"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_every_route_and_method_of_all_eight_services_is_inventoried_with_its_rule() -> None:
    done = subprocess.run(
        [sys.executable, "scripts/route_rules.py", "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=280,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:] or done.stdout[-2000:]
    rows = json.loads(done.stdout.strip().splitlines()[-1])
    seen = {(r["service"], r["method"].upper(), r["path"]) for r in rows}
    assert {r["service"] for r in rows} == set(SERVICES)
    for row in rows:
        assert row["rule"] in RULES or row["rule"].startswith("reader_of:"), row
    for service in SERVICES:
        doc = json.loads((ROOT / "services" / f"{service}-service" / "openapi.json").read_text())
        documented = {(service, m.upper(), p) for p, ops in doc["paths"].items() for m in ops if m in METHODS}
        missing = sorted(documented - seen)
        assert not missing, f"{service}: {len(missing)} documented routes not inventoried, first {missing[:5]}"
    # The rows the isolation probe skips, and a route served outside the committed document.
    assert ("platform", "POST", "/v1/auth/sign-in") in seen
    assert ("platform", "GET", "/v1/me") in seen
    assert ("agents", "GET", "/v1/threads/{thread_id}/runs/{run_id}/events") in seen
    assert ("agents", "GET", "/chat/threads") in seen


def test_a_bare_route_and_a_websocket_are_undeclared_and_red_past_the_baseline() -> None:
    rr = route_rules()
    app = FastAPI()

    @app.get("/v1/bare")
    async def bare(request: Request) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        # A check made inside the handler only: the route itself declares nothing.
        if request.headers.get("x-api-key"):
            return {"refused": "yes"}
        return {"ok": "yes"}

    @app.get("/v1/agents-list")
    async def listed(p: object = Depends(reader_of("agents"))) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"ok": "yes"}

    @app.put("/v1/things/{thing_id}")
    async def change(thing_id: str, p: CurrentPrincipal) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"id": thing_id}

    @app.post("/internal/fire")
    async def fire(p: CurrentService) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"ok": "yes"}

    @app.websocket("/v1/live")
    async def live(ws: WebSocket) -> None:  # pyright: ignore[reportUnusedFunction]
        await ws.close()

    rows = rr.inventory(app, service="fixture")
    rule = {(r.method.upper(), r.path): r.rule for r in rows}
    assert rule[("GET", "/v1/bare")] == "undeclared"
    assert rule[("GET", "/v1/agents-list")] == "reader_of:agents"
    assert rule[("PUT", "/v1/things/{thing_id}")] == "principal"
    assert rule[("POST", "/internal/fire")] == "service"
    assert [r for r in rows if r.path == "/v1/live" and r.rule == "undeclared"], rows

    grown = rr.grown(rows, "fixture GET /v1/bare\n")
    assert grown == [f"fixture {r.method.upper()} /v1/live" for r in rows if r.path == "/v1/live"]
    assert rr.grown(rows, "fixture GET /v1/bare\n" + "".join(f"{g}\n" for g in grown)) == []
