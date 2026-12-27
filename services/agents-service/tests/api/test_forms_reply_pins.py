"""Every hosted-form route's reply, status and error code, value by value, by failure mode: a link opened before
sign-in answering more or less than it did, or with another status or code, for a good link, a token that is not one
of ours, a token made for another slug; the builder routes changing a
key; a body field a caller sends being refused or a stray one passing. Regenerate only for an intended change:
`AGENTS_REPIN=1` writes what the routes answer now to `fixtures/reply-pins-forms.json`."""

from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import event

from ops_files_client import FilesClient
from ops_files_client.testing import FakeFilesService
from ops_identity import ServiceClient, dev_service_signer
from ops_identity.client import ServiceUnreachable
from tests.api.test_forms import OUTSIDER, VALUES, live, shared
from tests.api.test_team_default_agent import Stack, stack  # noqa: F401  # pyright: ignore[reportUnusedImport]
from tests.engine.test_lifecycle_rights import BUILDER, VIEWER

from .test_reply_pins import FIXTURES, answer, compare

# A form's slug ends in a generated tail, and an error message names the form's generated id.
_TAILS = re.compile(r"(-[0-9a-f]{6})\b|form_[0-9a-f]{12}|(fk\.[^\"]+)")


def _seen(r: httpx.Response) -> dict[str, Any]:
    out = answer(r)
    return json.loads(
        _TAILS.sub(lambda m: "-<tail>" if m.group(1) else "<token>" if m.group(2) else "<form>", json.dumps(out))
    )


async def test_the_form_routes_keep_every_key_value_and_error_object(stack: Stack) -> None:  # noqa: F811
    c, _ = stack
    await live(c)
    seen: dict[str, Any] = {}
    form = await shared(c, title="Ask for a payment plan", description="Tell us what has changed.")
    slug, token, fid = form["slug"], form["token"], form["id"]
    seen["create"] = _seen(await c.post("/v1/workflows/payment_plan/forms", json={"mode": "members"}, headers=BUILDER))
    seen["create.stray"] = _seen(
        await c.post("/v1/workflows/payment_plan/forms", json={"mode": "members", "colour": "red"}, headers=BUILDER)
    )
    seen["create.badCap"] = _seen(
        await c.post("/v1/workflows/payment_plan/forms", json={"dailyCap": 0}, headers=BUILDER)
    )
    seen["list"] = _seen(await c.get("/v1/workflows/payment_plan/forms", headers=BUILDER))
    seen["list.viewer"] = _seen(await c.get("/v1/workflows/payment_plan/forms", headers=VIEWER))
    seen["update"] = _seen(await c.patch(f"/v1/forms/{fid}", json={"afterText": "Thanks."}, headers=BUILDER))
    seen["update.outsider"] = _seen(await c.patch(f"/v1/forms/{fid}", json={"paused": True}, headers=OUTSIDER))
    seen["update.missing"] = _seen(await c.patch("/v1/forms/form_missing1", json={}, headers=BUILDER))
    public = f"/v1/forms/public/{slug}"
    seen["public"] = _seen(await c.get(public, params={"t": token}))
    seen["public.notOurs"] = _seen(await c.get(public, params={"t": "not-a-token"}))
    seen["public.otherSlug"] = _seen(await c.get("/v1/forms/public/another-form", params={"t": token}))
    # The same team, form id and secret under another tenant's name: the form is not that tenant's.
    _, team, form_id, secret = token.rsplit(".", 3)
    elsewhere = f"fk.tenant_elsewhere.{team}.{form_id}.{secret}"
    seen["public.otherTenant"] = _seen(await c.get(public, params={"t": elsewhere}))
    seen["submit"] = _seen(await c.post(f"{public}/submit", params={"t": token}, json={"values": VALUES}))
    seen["submit.stray"] = _seen(
        await c.post(f"{public}/submit", params={"t": token}, json={"values": VALUES, "extra": 1})
    )
    seen["files.noFiles"] = _seen(await c.post(f"{public}/files", params={"t": token}, content=b"x"))
    seen["rotate"] = _seen(await c.post(f"/v1/forms/{fid}/rotate", headers=BUILDER))
    seen["public.rotated"] = _seen(await c.get(public, params={"t": token}))
    members = await shared(c, mode="members", title="Members only")
    seen["members"] = _seen(await c.get(f"/v1/forms/{members['slug']}/members", headers=BUILDER))
    seen["members.outsider"] = _seen(await c.get(f"/v1/forms/{members['slug']}/members", headers=OUTSIDER))
    compare(seen, FIXTURES / "reply-pins-forms.json")


async def test_each_builder_form_route_holds_one_transaction(stack: Stack) -> None:  # noqa: F811
    """A share whose row and token hash land in separate transactions leaves a form no link opens when the second
    fails; a change read back from another moment than it was written."""
    c, rt = stack
    await live(c)
    fid = (await shared(c))["id"]
    steps: list[tuple[str, str, str, object]] = [
        ("create", "POST", "/v1/workflows/payment_plan/forms", {"mode": "members"}),
        ("list", "GET", "/v1/workflows/payment_plan/forms", None),
        ("rotate", "POST", f"/v1/forms/{fid}/rotate", None),
        ("update", "PATCH", f"/v1/forms/{fid}", {"paused": True}),
    ]
    begun: list[int] = []

    def began(_conn: object) -> None:
        begun.append(1)

    event.listen(rt.db.sync_engine, "begin", began)
    counts: dict[str, int] = {}
    for name, method, path, body in steps:
        begun.clear()
        r = await c.request(method, path, json=body, headers=BUILDER)
        assert r.status_code in (200, 201), (name, r.text)
        counts[name] = len(begun)
    assert counts == {name: 1 for name, *_ in steps}, counts


async def test_a_form_upload_holds_no_connection_while_files_stores_it(stack: Stack) -> None:  # noqa: F811
    """A connection held across files-service's answer, to an upload or to whether files are scanned: a slow answer
    holds the pool, and a tenant's uploads stall every other request. A form that does not open when files-service is
    down."""
    c, rt = stack
    await live(c)
    form = await shared(c)
    held: list[int] = []
    out: list[int] = []
    event.listen(rt.db.sync_engine, "checkout", lambda *_: out.append(1))
    event.listen(rt.db.sync_engine, "checkin", lambda *_: out.pop())

    async def write(*_: object, **__: object) -> object:
        held.append(len(out))
        return SimpleNamespace(file=SimpleNamespace(id="file_1", name="statement.pdf"))

    async def scanning(*_: object) -> bool:
        held.append(len(out))
        return True

    async def unreachable(*_: object) -> bool:
        raise ServiceUnreachable("files did not answer")

    page = f"/v1/forms/public/{form['slug']}"
    rt.start_files = SimpleNamespace(scanning=unreachable)
    dark = await c.get(page, params={"t": form["token"]})
    assert dark.status_code == 200 and "filesScanned" not in dark.json()["data"]["form"], dark.text
    rt.start_files = SimpleNamespace(write=write, scanning=scanning)
    seen = await c.get(page, params={"t": form["token"]})
    assert (seen.json()["data"]["form"].get("filesScanned"), held) == (True, [0])
    held.clear()
    r = await c.post(
        f"/v1/forms/public/{form['slug']}/files", params={"t": form["token"], "name": "statement.pdf"}, content=b"%PDF"
    )
    assert (r.status_code, r.json()["data"], held) == (201, {"fileId": "file_1", "name": "statement.pdf"}, [0])


def files_at(http: httpx.AsyncClient) -> FilesClient:
    """files-service with the long limits an upload needs: three tries of 30 seconds."""
    return FilesClient(
        ServiceClient(http, dev_service_signer(), "agents", "files", ["files:view"], timeout=30, retries=2)
    )


async def test_a_form_opens_in_under_3_seconds_while_files_service_is_silent(stack: Stack) -> None:  # noqa: F811
    """A visitor who waits out an upload's limits: the form's page gives up first and says it cannot be opened."""
    c, rt = stack
    await live(c)
    form = await shared(c)
    asked: list[int] = []

    async def silent(_: httpx.Request) -> httpx.Response:
        asked.append(1)
        await asyncio.sleep(30)
        return httpx.Response(200)

    rt.start_files = files_at(httpx.AsyncClient(transport=httpx.MockTransport(silent), base_url="http://files"))
    async with asyncio.timeout(3):
        r = await c.get(f"/v1/forms/public/{form['slug']}", params={"t": form["token"]})
    assert (r.status_code, "filesScanned" in r.json()["data"]["form"], asked) == (200, False, [1]), r.text


PLAIN = httpx.Response(502, json={"error": "Bad gateway"})
BROKEN = httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"not gzip"))


@pytest.mark.parametrize(
    ("files", "said"),
    [
        pytest.param(FakeFilesService(scanning=True).client(service="agents"), True, id="scanned"),
        pytest.param(FakeFilesService(scanning=False).client(service="agents"), None, id="not scanned"),
        pytest.param(FakeFilesService().client(service="agents", scopes=[]), None, id="refused"),
        pytest.param(files_at(httpx.AsyncClient(transport=httpx.MockTransport(lambda _: PLAIN), base_url="http://f")),
                     None, id="error in plain text"),
        pytest.param(files_at(httpx.AsyncClient(transport=httpx.MockTransport(lambda _: BROKEN), base_url="http://f")),
                     None, id="broken compressed body"),
    ],
)  # fmt: skip
async def test_a_form_says_files_are_scanned_only_when_files_service_says_so(
    stack: Stack,  # noqa: F811
    files: FilesClient,
    said: bool | None,
) -> None:
    """A form that does not open over an answer it cannot read or a refusal; one that tells whoever holds the link
    that its files are not scanned."""
    c, rt = stack
    await live(c)
    form = await shared(c)
    rt.start_files = files
    r = await c.get(f"/v1/forms/public/{form['slug']}", params={"t": form["token"]})
    assert (r.status_code, r.json().get("data", {}).get("form", {}).get("filesScanned")) == (200, said), r.text
    assert said or "filesScanned" not in r.json()["data"]["form"], r.text
