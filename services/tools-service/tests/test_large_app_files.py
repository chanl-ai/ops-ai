"""A large file of SharePoint, Confluence, Zendesk or Amazon S3 read through the gateway with the builtin plugin, by
failure mode: the plugin refuses the file or holds it whole, a download redirected off the plugin's hosts is followed,
an ordinary call answers a file it cannot hold or refuses a small one, and a listing leaves a large file out or hides
its size. Each app is an in-process stand-in that answers only its own sign-in, behind the real routes."""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import sys
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_identity import Auth, Identity, ServiceAuth, service_verifiers
from ops_plugin_sdk import Plugin
from ops_plugin_sdk.loader import Loaded
from ops_plugin_sdk.testing import Fake, call
from ops_service_kit.settings import Settings
from ops_tools.egress import EgressPolicy
from ops_tools.plugins.host import PluginHost
from ops_tools.store.connections import ConnectionStore
from ops_tools.store.egress import EgressStore
from ops_tools.store.modules import ModuleStore
from ops_tools.store.plugin_bindings import PluginBindings

from .conftest import build_app, opa_client, service_headers, team_credential
from .test_plugin_sign_in import TEAM, TOKEN, admin
from .test_review_decisions import introspect, jwks
from .test_source_file_stream import FILE_BYTES, MB, STREAMED, SYNC_SCOPES, Answer, FileStore, Rig, pattern

# Last on the path, so plugins the caller put on it are the ones tested.
sys.path.append(str(Path(__file__).resolve().parents[3] / "builtin-plugins"))

SMALL = b"%PDF-1.7 a short plan"
WHEN = "2026-11-02T09:00:00Z"
GRAPH, TENANT_SITE = "graph.microsoft.com", "contoso.sharepoint.com"
MEDIA = "api.media.atlassian.com"
WIKI, HELP, BUCKETS = "wiki.harborpine.test", "help.harborpine.test", "s3.harborpine.test"
OUTSIDE = "files.elsewhere.test"


async def arriving(size: int) -> AsyncIterator[bytes]:
    for chunk in pattern(size):
        yield chunk


@dataclass
class System(FileStore):
    """One app: `routes` answers its own addresses by host and path; a file's bytes are at `download`."""

    app: App = field(kw_only=True)
    size: int = FILE_BYTES
    # Where the app sends a download on to, when it redirects.
    media_host: str = ""
    signed: str = ""

    def __post_init__(self) -> None:
        self.media_host = self.media_host or self.app.media_host
        self.signed = self.signed or self.app.signed

    def reply(self, request: httpx.Request) -> httpx.Response:
        at = f"{request.url.host}{request.url.path}"
        if at.endswith(("/oauth2/v2.0/token", "/oauth/tokens")):
            return httpx.Response(200, json={"access_token": TOKEN, "token_type": "Bearer", "expires_in": 3600})
        self.asked.append(at)
        if not request.headers.get("authorization", "").startswith(self.signed):
            return httpx.Response(401)
        if at == self.app.download and self.media_host:
            return httpx.Response(302, headers={"location": f"https://{self.media_host}/media/plan.pdf"})
        if at in (self.app.download, f"{self.media_host}/media/plan.pdf"):
            headers = {"content-type": "application/pdf", "content-length": str(self.size), "etag": '"v1"'}
            if request.method == "HEAD":
                return httpx.Response(200, headers=headers)
            return httpx.Response(
                200, headers=headers, content=SMALL if self.size == len(SMALL) else arriving(self.size)
            )
        found = self.app.routes(self.size).get(at)
        if found is None:
            return httpx.Response(404)
        return httpx.Response(200, text=found) if isinstance(found, str) else httpx.Response(200, json=found)

    async def answer(self, request: httpx.Request) -> httpx.Response:
        return self.reply(request)


@dataclass(frozen=True)
class App:
    """A builtin plugin, how a team signs in to it, and its stand-in's one large file."""

    name: str
    get_tool: str
    file_id: str
    download: str
    # What the Authorization header of every request begins with.
    signed: str
    routes: Callable[[int], dict[str, Any]]
    # The call that lists the file, and the key its rows are under.
    list_call: tuple[str, dict[str, Any]]
    rows: str = "items"
    media_host: str = ""
    settings: dict[str, str] = field(default_factory=dict[str, str])
    credentials: dict[str, str] = field(default_factory=dict[str, str])
    # The settings of the team's own OAuth client, for an app signed in to on its own page.
    oauth: dict[str, str] | None = None

    @property
    def plugin(self) -> Plugin:
        return importlib.import_module(f"ops_plugin_{self.name}").plugin


def graph(size: int) -> dict[str, Any]:
    item = {
        "id": "f1", "name": "plan.pdf", "size": size, "eTag": "v1", "lastModifiedDateTime": WHEN,
        "file": {"mimeType": "application/pdf"}, "webUrl": f"https://{TENANT_SITE}/sites/hr/Plans/plan.pdf",
    }  # fmt: skip
    root = f"{GRAPH}/v1.0"
    delta = {"value": [item], "@odata.deltaLink": f"https://{root}/drives/d1/root/delta?token=t1"}
    return {
        f"{root}/sites/root": {"webUrl": f"https://{TENANT_SITE}"},
        f"{root}/drives/d1/items/f1": item,
        f"{root}/drives/d1/items/f1/permissions": {"value": []},
        f"{root}/drives/d1/root/delta": delta,
    }


def wiki(size: int) -> dict[str, Any]:
    attachment = {
        "id": "a1", "title": "plan.pdf", "version": {"number": 1, "when": WHEN},
        "extensions": {"mediaType": "application/pdf", "fileSize": size},
        "_links": {"download": "/download/attachments/900/plan.pdf"},
    }  # fmt: skip
    root = f"{WIKI}/rest/api/content"
    return {
        f"{root}/a1": attachment,
        f"{root}/900": {"id": "900", "title": "Plans", "version": {"number": 1, "when": WHEN}},
        f"{root}/900/child/attachment": {"results": [attachment]},
    }


def help_centre(size: int) -> dict[str, Any]:
    attachment = {
        "id": 77, "article_id": 900, "file_name": "plan.pdf", "content_type": "application/pdf", "size": size,
        "updated_at": WHEN, "content_url": f"https://{HELP}/hc/article_attachments/77/plan.pdf",
    }  # fmt: skip
    root = f"{HELP}/api/v2/help_center"
    return {
        f"{root}/articles/attachments/77": {"article_attachment": attachment},
        f"{root}/en-us/articles/900": {"article": {"id": 900, "title": "Plans", "updated_at": WHEN}},
        f"{root}/articles/900/attachments": {"article_attachments": [attachment]},
    }


def buckets(size: int) -> dict[str, Any]:
    row = f"<Key>Plans/plan.pdf</Key><Size>{size}</Size><LastModified>{WHEN}</LastModified><ETag>v1</ETag>"
    return {f"{BUCKETS}/archive": f"<ListBucketResult><Contents>{row}</Contents></ListBucketResult>"}


APPS = [
    App(
        "sharepoint", "get_file", "d1:f1", f"{GRAPH}/v1.0/drives/d1/items/f1/content", f"Bearer {TOKEN}", graph,
        ("list_files", {"source": {"libraries": ["d1"]}}), media_host=TENANT_SITE, oauth={},
    ),
    App(
        "confluence", "get_page", "att:a1", f"{WIKI}/download/attachments/900/plan.pdf", "Basic ", wiki,
        ("get_page", {"source": {"attachments": True}, "id": "900"}), rows="children", media_host=MEDIA,
        settings={"site_url": f"https://{WIKI}"}, credentials={"username": "sync@harborpine.test", "password": TOKEN},
    ),
    App(
        "zendesk", "get_article", "att:900:77", f"{HELP}/hc/article_attachments/77/plan.pdf", f"Bearer {TOKEN}",
        help_centre, ("get_article", {"source": {"attachments": True}, "id": "900:en-us"}), rows="children",
        oauth={"site_url": f"https://{HELP}"},
    ),
    App(
        "s3", "get_file", "archive/Plans/plan.pdf", f"{BUCKETS}/archive/Plans/plan.pdf",
        "AWS4-HMAC-SHA256 Credential=AKIATEST/", buckets, ("list_files", {"source": {"folders": ["archive"]}}),
        settings={"endpoint_url": f"https://{BUCKETS}"},
        credentials={"accessKeyId": "AKIATEST", "secretAccessKey": TOKEN, "region": "us-east-1"},
    ),
]  # fmt: skip
each_app = pytest.mark.parametrize("app", APPS, ids=lambda a: a.name)


@dataclass
class AppRig:
    system: System
    gateway: FastAPI
    sync: dict[str, str]

    async def fetch(self, path: str, key: str) -> Answer:
        """The app's file asked for as kb-service asks. Rig drives the gateway with its own store's call, whose tool
        and input are replaced here by this app's."""
        app = self.system.app

        async def asking(scope: Any, receive: Any, send: Any) -> None:
            async def asked() -> Any:
                message = await receive()
                tool = app.plugin.manifest.operation(app.get_tool)
                given: dict[str, Any] = {"tool": tool, "input": {"source": {}, "id": app.file_id}}
                body = {**json.loads(message["body"]), **given}
                return {**message, "body": json.dumps(body).encode()}

            await self.gateway(scope, asked, send)

        return await Rig(cast(FastAPI, asking), self.system).call(path, self.sync, key=key)


async def turn_on(client: httpx.AsyncClient, app: App, tenant: str) -> None:
    """The plugin on for the team, signed in with the team's own account."""
    who, at = admin(tenant), f"plugin:{app.plugin.manifest.id}"
    on: dict[str, Any] = {"enabled": True, "settings": app.settings, "credentials": app.credentials}
    if app.oauth is not None:
        on["credentialId"] = await team_credential(client, who, at, settings=app.oauth)
    r = await client.put(f"/v1/apps/{at}/team", json=on, headers=who)
    assert r.status_code == 200, r.text
    if app.oauth is None:
        return
    account = r.json()["data"]["connectionId"]
    r = await client.post(f"/v1/apps/{at}/accounts/{account}/sign-in", json={"account": "team"}, headers=who)
    assert r.status_code == 200, r.text
    state = parse_qs(urlsplit(str(r.json()["data"]["authorizeUrl"])).query)["state"][0]
    r = await client.post("/v1/sign-ins/complete", json={"state": state, "code": "c1"}, headers=who)
    assert r.status_code == 200, r.text


@pytest.fixture
async def rig(engine: AsyncEngine, seed: dict[str, Any], tenant: str, app: App) -> AsyncIterator[AppRig]:
    settings, system = Settings(), System(app=app)
    auth = Auth(
        Identity(audience="tools", jwks=jwks, introspect=introspect, key_cache_s=0),
        ServiceAuth(
            audience="tools",
            verifiers=service_verifiers(settings, "tools"),
            scopes={**settings.service_scopes, "kb": SYNC_SCOPES},
        ),
    )
    loaded = [Loaded(app.name, app.plugin, None)]
    async with opa_client() as opa, httpx.AsyncClient(transport=httpx.MockTransport(system.answer)) as upstream:
        # The lookup after a sign-in goes through the host's own client and policy.
        host = PluginHost(
            ModuleStore(engine), PluginBindings(engine), {}, loaded, ConnectionStore(engine),
            http=upstream, policy=EgressPolicy(EgressStore(engine)),
        )  # fmt: skip
        gateway = build_app(engine, seed, tenant, opa=opa, upstream=upstream, auth=auth, plugins=host)
        async with (
            gateway.router.lifespan_context(gateway),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway), base_url="http://tools") as client,
        ):
            await turn_on(client, app, tenant)
            system.asked.clear()
            yield AppRig(system, gateway, service_headers(tenant, "kb", SYNC_SCOPES, TEAM))


@each_app
async def test_a_large_file_of_each_app_is_handed_on_whole_as_it_downloads(rig: AppRig, app: App) -> None:
    got = await rig.fetch("/v1/calls/stream", "streamed")
    assert (got.status, got.headers["content-type"]) == (200, STREAMED), (got.status, got.line)
    item = json.loads(got.line)["output"]
    assert (item["id"], item["encoding"], item["size"]) == (app.file_id, "stream", FILE_BYTES), item
    expected = hashlib.sha256()
    for chunk in pattern(FILE_BYTES):
        expected.update(chunk)
    assert (got.finished, got.size, got.sha256.hexdigest()) == (True, FILE_BYTES, expected.hexdigest())
    assert rig.system.asked[-1] == (f"{app.media_host}/media/plan.pdf" if app.media_host else app.download)


@pytest.mark.parametrize("app", [a for a in APPS if a.media_host], ids=lambda a: a.name)
async def test_a_download_redirected_off_the_plugins_hosts_is_refused_and_never_asked_for(
    rig: AppRig, app: App
) -> None:
    rig.system.media_host = OUTSIDE
    got = await rig.fetch("/v1/calls/stream", "moved")
    assert got.status == 200, (got.status, got.line)
    data = json.loads(got.line)["data"]
    assert (data["ok"], data["output"]["error"]["code"]) == (False, "EGRESS_DENIED"), data
    assert rig.system.asked[-1] == app.download, rig.system.asked


@each_app
async def test_an_ordinary_call_answers_a_small_file_whole_and_refuses_a_large_one(rig: AppRig, app: App) -> None:
    large = json.loads((await rig.fetch("/v1/calls", "large")).line)["data"]
    assert (large["ok"], large["output"]["error"]["code"]) == (False, "RESPONSE_TOO_LARGE"), large
    rig.system.size = len(SMALL)
    small = json.loads((await rig.fetch("/v1/calls", "small")).line)["data"]
    assert small["ok"], small
    item = small["output"]
    assert (item["id"], item["encoding"], base64.b64decode(item["content"])) == (app.file_id, "base64", SMALL), item


@each_app
def test_a_large_file_is_listed_with_its_size_and_not_left_out(app: App) -> None:
    system = System(app=app, size=60 * MB, signed="Bearer ")
    tool, args = app.list_call
    settings = {"sharepoint_url": f"https://{TENANT_SITE}", **app.settings, **(app.oauth or {})}
    with httpx.Client(transport=httpx.MockTransport(system.reply)) as client:
        listed = call(app.plugin, tool, args, settings, Fake(client, TOKEN))
    assert [(r.get("size"), r.get("skipped")) for r in listed[app.rows]] == [(60 * MB, None)], listed
