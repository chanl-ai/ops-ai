"""What each shape of API key reaches today: every route and method of all eight services, called with a key of each
shape, recorded as allow, deny or undecided, so the change that moves keys onto the grid can be checked against it.

    OWNER_PASSWORD=... uv run python scripts/key_reach_probe.py --origin http://127.0.0.1:<console port> \
      --owner <email> --team <id> [--write]

Run it only on a throwaway stack: one the use-case runner started for this run (its own database, named in
OPS_USECASE_DB as ops_usecase_*, dropped when the run ends) on a loopback address. Any other origin is refused before a
request is sent, since the recording makes keys, writes and deletes. Models and outbound calls are the runner's stubs.

The eight key shapes are the ones platform-service makes today (`ApiKeyIn`): read, or read and write, times no pin, an
agent, a workflow or an MCP link. For each shape the probe seeds one record of each kind in the team (the isolation
probe's `seed`), makes the key, calls every GET first and then every write, revokes the key and removes the records,
so each shape starts from the same state. A path parameter is filled with a seeded record's id where one is listed
under that path, and `missing` otherwise. The MCP tool path (`Identity.bearer`, no FastAPI dependency) is one more row
per shape: POST /mcp/{team} with an MCP `initialize`.

A row is allow (2xx), deny (401 or 403, with the error code kept: `api_key_refused`, `team_forbidden`, a scope or a
cell) or undecided (400, 404, 409, 422, 429, 5xx, no answer in time). Rows carry no ids, times or statuses beyond
that, and are sorted, so two runs on the same commit write the same scripts/access-baselines/key-reach.json. The file
also counts undecided rows by service, and the inventory routes (scripts/route_rules.py) not recorded, by reason.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import route_rules  # noqa: E402
import team_isolation_probe as iso  # noqa: E402
from sample_team import items, service_urls, sign_in  # noqa: E402

OUT = ROOT / "scripts/access-baselines/key-reach.json"
TIMEOUT_S = 20.0
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


@dataclass(frozen=True)
class Shape:
    scopes: tuple[str, ...]
    # None, or the kind of record the key is pinned to.
    pin: str | None

    @property
    def name(self) -> str:
        return f"{'+'.join(self.scopes)}/{self.pin or 'any'}"


PINS = (None, "agent", "workflow", "mcp_link")
SHAPES = tuple(Shape(scopes, pin) for scopes in (("read",), ("read", "write")) for pin in PINS)


def key_body(shape: Shape, target_id: str) -> dict[str, Any]:
    """The body POST /v1/api-keys takes for `shape`, pinned to `target_id` when the shape has a pin."""
    body: dict[str, Any] = {"name": f"Key reach {shape.name}", "scopes": list(shape.scopes)}
    if shape.pin is not None:
        body["target"] = {"kind": shape.pin, "id": target_id}
    return body


@dataclass(frozen=True)
class Outcome:
    outcome: str  # allow, deny or undecided
    code: str | None = None


def _code(r: httpx.Response) -> str | None:
    try:
        body = r.json()
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return str(code) if code else None


def call(client: httpx.Client, method: str, path: str, **kw: Any) -> Outcome:
    """One call, classed by its status: 2xx allow, 401 and 403 deny with their error code, the rest undecided."""
    try:
        r = client.request(method, path, timeout=TIMEOUT_S, **kw)
    except httpx.TimeoutException:
        return Outcome("undecided", "timeout")
    if 200 <= r.status_code < 300:
        return Outcome("allow")
    if r.status_code in (401, 403):
        return Outcome("deny", _code(r))
    return Outcome("undecided", _code(r) or str(r.status_code))


def throwaway(origin: str) -> str | None:
    """Why `origin` is not a throwaway stack, or None when it is one."""
    host = httpx.URL(origin).host
    if host not in LOOPBACK:
        return f"{origin} is not a loopback address"
    if not os.environ.get("OPS_USECASE_DB", "").startswith("ops_usecase_"):
        return "OPS_USECASE_DB names no use-case database, so this stack is not one the runner made for this run"
    return None


# ── The recording ─────────────────────────────────────────────────────────────────────────────────────────────────


def _filled(path: str, params: list[str], by_path: dict[tuple[str, str], list[str]], service: str) -> str:
    """`path` with each parameter replaced: a seeded id listed under the path before it, else `missing`."""
    url = path
    for p in params:
        prefix = url.split("{" + p + "}")[0].rstrip("/")
        ids = by_path.get((service, prefix.split("/missing")[0]), [])
        url = url.replace("{" + p + "}", ids[0] if ids else "missing")
    return url


def _target(owner: Any, pin: str | None, made: list[tuple[str, str]]) -> str:
    """An id of the team's record of the pinned kind, from what was seeded or listed; `missing` when none."""
    if pin is None:
        return ""
    if pin == "agent":
        return next((i for k, i in made if k == "agent"), "missing")
    service, path = {"workflow": ("agents", "/v1/workflows"), "mcp_link": ("tools", "/v1/mcp-links")}[pin]
    r = owner(service).get(path, params={"pageSize": 1})
    rows = items(r.json().get("data")) if r.status_code == 200 and r.content else []
    return str(rows[0]["id"]) if rows else "missing"


def record_shape(owner: Any, team: str, shape: Shape) -> list[dict[str, Any]]:
    made: list[tuple[str, str]] = []
    rows: list[dict[str, Any]] = []
    try:
        iso.seed(owner, made)
        owned = iso.collect(owner, team, {i for _, i in made})
        created = owner("platform").post("/v1/api-keys", json=key_body(shape, _target(owner, shape.pin, made)))
        if created.status_code >= 300:
            return [
                {
                    "shape": shape.name,
                    "service": "platform",
                    "method": "POST",
                    "path": "/v1/api-keys",
                    "outcome": "not_made",
                    "code": _code(created),
                }
            ]
        made_key = created.json()["data"]
        secret, key_id = made_key["secret"], made_key["key"]["id"]
        try:
            ordered = [
                (service, route)
                for writes in (False, True)
                for service in iso.ALL_SERVICES
                for route in iso.routes(service, methods=iso.METHODS, skip=None)
                if (route.method != "GET") == writes
            ]
            for service, route in ordered:
                client = httpx.Client(base_url=owner.urls[service], headers={"X-API-Key": secret})
                with client:
                    url = _filled(route.path, route.params, owned.by_path, service)
                    kw: dict[str, Any] = {} if route.method in ("GET", "DELETE") else {"json": {}}
                    got = call(client, route.method, url, **kw)
                rows.append(
                    {
                        "shape": shape.name,
                        "service": service,
                        "method": route.method,
                        "path": route.path,
                        "outcome": got.outcome,
                        "code": got.code,
                    }
                )
            with httpx.Client(base_url=owner.urls["tools"], headers={"Authorization": f"Bearer {secret}"}) as mcp:
                init = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "key-reach", "version": "1"},
                    },
                }
                got = call(
                    mcp, "POST", f"/mcp/{team}", json=init, headers={"Accept": "application/json, text/event-stream"}
                )
            rows.append(
                {
                    "shape": shape.name,
                    "service": "tools",
                    "method": "POST",
                    "path": "/mcp/{team}",
                    "outcome": got.outcome,
                    "code": got.code,
                }
            )
        finally:
            owner("platform").post(f"/v1/api-keys/{key_id}/revoke")
    finally:
        iso.remove(owner, made)
    return rows


def not_recorded(recorded: set[tuple[str, str, str]]) -> dict[str, dict[str, int]]:
    """The inventory's routes the recording did not call, counted by reason and service."""
    out: dict[str, Counter[str]] = {}
    for row in route_rules.all_rows():
        if (row.service, row.method, row.path) in recorded:
            continue
        reason = {"WEBSOCKET": "websocket", "MOUNT": "mounted app"}.get(row.method, "not in the committed document")
        out.setdefault(reason, Counter())[row.service] += 1
    return {reason: dict(sorted(c.items())) for reason, c in sorted(out.items())}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--origin", required=True)
    ap.add_argument("--owner", help="an admin of the team; password in OWNER_PASSWORD")
    ap.add_argument("--team", help="the team the keys are made in")
    ap.add_argument("--write", action="store_true", help=f"write {OUT.relative_to(ROOT)}")
    args = ap.parse_args(argv)
    # Before any other argument is read or any request sent: the recording makes keys and writes.
    refused = throwaway(args.origin)
    if refused:
        raise SystemExit(f"key-reach: refused: {refused}")
    if not (args.owner and args.team):
        raise SystemExit("key-reach: give --owner and --team")
    urls = service_urls(args.origin)
    urls.setdefault("models", f"http://127.0.0.1:{os.environ.get('OPS_MODELS_PORT', '8730')}")
    urls.setdefault("runner", f"http://127.0.0.1:{os.environ.get('OPS_RUNNER_PORT', '8770')}")
    owner = sign_in(urls, args.owner, os.environ["OWNER_PASSWORD"], args.team)
    rows: list[dict[str, Any]] = []
    for shape in SHAPES:
        rows += record_shape(owner, args.team, shape)
        print(f"key-reach: {shape.name}: {Counter(r['outcome'] for r in rows if r['shape'] == shape.name)}", flush=True)
    rows.sort(key=lambda r: (r["shape"], r["service"], r["path"], r["method"]))
    undecided = Counter(r["service"] for r in rows if r["outcome"] == "undecided")
    table = {
        "shapes": [s.name for s in SHAPES],
        "undecidedByService": dict(sorted(undecided.items())),
        "notRecorded": not_recorded({(r["service"], r["method"], r["path"]) for r in rows}),
        "rows": rows,
    }
    text = json.dumps(table, indent=1, sort_keys=True) + "\n"
    if args.write:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(text)
        print(f"key-reach: wrote {len(rows)} rows to {OUT.relative_to(ROOT)}")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
