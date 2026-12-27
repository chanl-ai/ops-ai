"""The key id on the request log line, by failure mode: a key call whose `http.request` line names no key (on a
route FastAPI resolves, or on the MCP path through `Identity.bearer`, first call or from the key cache), a person's
line naming one, the id costing a store read or a service call, and the line carrying the key's text, its prefix,
its hash, its maker or the request body.

The field is `key_id`, the key's row id from introspection (`apiKey.id`), written through the real
`install_error_handlers` middleware."""

# No `from __future__ import annotations`: the test routes name local objects in Depends(), which FastAPI would
# otherwise resolve as strings against module globals.

import hashlib
import io
import json
import logging
from collections.abc import Generator
from typing import Annotated, Any

import httpx
import pytest
from fastapi import Depends, FastAPI, Header

from ops_identity import Identity, Principal
from ops_service_kit.http import install_error_handlers
from ops_service_kit.logging import configure_logging
from ops_service_kit.request_timing import current

ROW_ID = "key_rwQxLm"
SECRET = "S3cretPartNeverLogged"
KEY = f"ok_{ROW_ID}.{SECRET}"
MCP_ROW_ID = "key_mcpLink"
MCP_KEY = f"ok_{MCP_ROW_ID}.AnotherSecretPart"
MAKER = "maker@bank.test"


@pytest.fixture
def out() -> Generator[io.StringIO]:
    stream = io.StringIO()
    root = logging.getLogger()
    level = root.level
    configure_logging(service="identity-test", stream=stream)
    yield stream
    root.setLevel(level)
    for h in [h for h in root.handlers if getattr(h, "stream", None) is stream]:
        root.removeHandler(h)


def request_lines(stream: io.StringIO) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in stream.getvalue().splitlines()]
    return [r for r in rows if r["event"] == "http.request"]


def introspected(row_id: str, scopes: list[str], target: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "kind": "api_key",
        "sub": "usr_maker",
        "email": MAKER,
        "name": "Maker",
        "tenantId": "ten_a",
        "teamId": "team_a",
        "scopes": scopes,
        "authMethod": "api_key",
        "apiKey": {"id": row_id, "target": target},
    }


class Platform:
    """platform-service's introspection, counted as the service call ServiceClient makes for it."""

    def __init__(self) -> None:
        self.calls = 0
        self.keys = {
            KEY: introspected(ROW_ID, ["read", "write"]),
            MCP_KEY: introspected(MCP_ROW_ID, ["read"], {"kind": "mcp_link", "id": "lnk_1"}),
        }

    async def jwks(self) -> dict[str, Any]:
        return {"keys": []}

    async def introspect(self, api_key: str) -> dict[str, Any] | None:
        self.calls += 1
        timing = current()
        if timing is not None:
            timing.add_service_call()
        return self.keys.get(api_key)


def app_for(identity: Identity) -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)

    @app.get("/v1/things")
    async def read(p: Annotated[Principal, Depends(identity.principal)]) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"kind": p.kind}

    @app.post("/v1/things")
    async def write(p: Annotated[Principal, Depends(identity.principal)]) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"kind": p.kind}

    @app.post("/mcp")
    async def mcp(authorization: Annotated[str | None, Header()] = None) -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        # As tools-service's MCP adapter resolves its caller: outside FastAPI's dependencies.
        p = await identity.bearer(authorization, "team_a")
        return {"kind": p.kind}

    return app


async def send(app: FastAPI, method: str, path: str, **kw: Any) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://svc") as c:
        return await c.request(method, path, **kw)


def identity(platform: Platform) -> Identity:
    dev = {"sub": "usr_dev", "email": "dev@bank.test", "tenant_id": "ten_a", "team_id": "team_a"}
    return Identity(audience="agents", jwks=platform.jwks, introspect=platform.introspect, dev_user=dev)


async def test_each_key_call_names_its_key_row_on_the_request_line_at_no_extra_cost(out: io.StringIO) -> None:
    platform = Platform()
    app = app_for(identity(platform))
    for _ in range(2):  # the first call introspects, the second is served from the key cache
        assert (await send(app, "GET", "/v1/things", headers={"X-API-Key": KEY})).status_code == 200
    for _ in range(2):
        r = await send(app, "POST", "/mcp", headers={"Authorization": f"Bearer {MCP_KEY}"})
        assert r.status_code == 200, r.text
    assert (await send(app, "GET", "/v1/things")).status_code == 200  # the dev person
    lines = request_lines(out)
    assert [line.get("key_id") for line in lines] == [ROW_ID, ROW_ID, MCP_ROW_ID, MCP_ROW_ID, None]
    # The id comes from what introspection already returned: one introspection per key, and no store read or service
    # call beyond it, so a cached key call costs what a person's call costs.
    assert platform.calls == 2
    costs = [(line["db.query_count"], line["http.client.call_count"]) for line in lines]
    assert costs == [(0, 1), (0, 0), (0, 1), (0, 0), (0, 0)]


async def test_the_request_line_holds_the_key_row_id_and_no_key_text_hash_maker_or_body(out: io.StringIO) -> None:
    app = app_for(identity(Platform()))
    body = {"note": "BODY-MARKER-7f3a"}
    r = await send(app, "POST", "/v1/things", headers={"X-API-Key": KEY}, json=body)
    assert r.status_code == 200, r.text
    (line,) = request_lines(out)
    assert line.get("key_id") == ROW_ID
    text = out.getvalue()
    for leaked in (
        KEY,
        SECRET,
        f"ok_{ROW_ID}",
        hashlib.sha256(KEY.encode()).hexdigest(),
        hashlib.sha256(SECRET.encode()).hexdigest(),
        MAKER,
        "BODY-MARKER-7f3a",
    ):
        assert leaked not in text, f"the log holds {leaked!r}"
