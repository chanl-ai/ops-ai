"""IMAP mailboxes read for the Email received trigger and Test connection, by failure mode: the
password leaves tools-service; a caller of one team names another team's secret; a host off the egress allow-list is
dialled; a token without `deployments:run`, or of another tenant, reads a mailbox; plain IMAP is used outside dev; Test
connection reports Connected when a check failed; a connection that breaks off reads as a refused password, which
stops the mailbox being read. GreenMail (compose) is the mailbox, reached on this machine's
private address as `mail.bank.test`, the way tools-service reaches any outside host."""

from __future__ import annotations

import base64
import os
import smtplib
import socket
import socketserver
import threading
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from email.message import EmailMessage
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_email import ImapMailSource
from ops_identity import Auth, dev_service_signer, install_auth
from ops_identity.testing import TEST_TOKEN_TTL_S, service_token
from ops_policy import context_of
from ops_service_kit.contract import response_checker
from ops_service_kit.http import install_error_handlers
from ops_service_kit.settings import Settings
from ops_store.testing import held_by_request
from ops_tools import mailboxes
from ops_tools.egress import EgressPolicy, OverrideResolver
from ops_tools.mailboxes import mailboxes_router
from ops_tools.secrets import SecretResolver
from ops_tools.store.egress import EgressStore
from ops_tools.store.secrets import SecretStore

from .conftest import credentials

SMTP = int(os.environ.get("OPS_GREENMAIL_SMTP_PORT", "3025"))
IMAP = int(os.environ.get("OPS_GREENMAIL_IMAP_PORT", "3143"))
HOST = "mail.bank.test"
SECRET = "INTAKE_IMAP_PASSWORD"
TEAM = "team_ops"


def private_address() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return str(s.getsockname()[0])
    finally:
        s.close()


def listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def headers(tenant: str, *, team: str | None = TEAM, scopes: list[str] | None = None) -> dict[str, str]:
    token = service_token(
        dev_service_signer(),
        service="agents",
        audience="tools",
        tenant_id=tenant,
        scopes=["deployments:run"] if scopes is None else scopes,
        team_id=team,
        ttl_s=TEST_TOKEN_TTL_S,
    )
    return {"Authorization": f"Bearer {token}"}


def deliver(to: str, n: int) -> None:
    m = EmailMessage()
    m["From"] = "registry@court.example"
    m["To"] = to
    m["Subject"] = f"Notice {n}"
    m["Message-ID"] = f"<notice-{n}-{to.split('@', maxsplit=1)[0]}@court.example>"
    m.set_content("A notice.")
    with smtplib.SMTP("127.0.0.1", SMTP) as s:
        s.send_message(m)


class Env:
    def __init__(self, client: httpx.AsyncClient, tenant: str, address: str, engine: AsyncEngine) -> None:
        self.client, self.tenant, self.address, self.engine = client, tenant, address, engine
        self.connection: dict[str, Any] = {
            "address": address,
            "provider": "imap",
            "host": HOST,
            "port": 143,
            "tls": False,
            "passwordSecret": SECRET,
        }

    async def post(self, path: str, **body: Any) -> httpx.Response:
        h = body.pop("headers", None) or headers(self.tenant)
        return await self.client.post(f"/v1/mailboxes/{path}", json={"connection": self.connection, **body}, headers=h)

    async def read(self, **body: Any) -> httpx.Response:
        return await self.post("read", **body)


def app_for(engine: AsyncEngine, environment: str = "dev", port: int = IMAP) -> FastAPI:
    settings = Settings()
    resolver = SecretResolver(SecretStore(engine), credentials())
    policy = EgressPolicy(EgressStore(engine), OverrideResolver({HOST: f"{private_address()}:{port}"}))
    app = FastAPI()
    install_error_handlers(app)
    install_auth(app, Auth.from_settings(settings, audience="tools"))
    app.include_router(mailboxes_router(settings.model_copy(update={"environment": environment}), resolver, policy))
    return app


def client(app: FastAPI) -> httpx.AsyncClient:
    """A client of `app` that fails on a reply its document does not list."""
    hooks = {"response": [response_checker(app)]}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tools", event_hooks=hooks)


@pytest.fixture
async def env(engine: AsyncEngine, tenant: str) -> AsyncIterator[Env]:
    if not (listening(SMTP) and listening(IMAP)):
        pytest.skip("GreenMail is not running (make db-up)")
    address = f"intake-{uuid.uuid4().hex[:8]}@bank.example"
    now = datetime.now(UTC)
    store = EgressStore(engine)
    await store.add(tenant, "host", HOST, actor="test", note="", at=now)
    await store.add(tenant, "range", f"{private_address()}/32", actor="test", note="", at=now)
    vault = credentials()
    blob = await vault.put("app-password", context=context_of(tenant, SECRET))
    await SecretStore(engine).create(tenant, TEAM, SECRET, blob, actor="sam", at=now)
    async with client(app_for(engine)) as c:
        yield Env(c, tenant, address, engine)


async def test_a_mailbox_is_read_with_its_secret_and_the_password_never_comes_back(env: Env) -> None:
    deliver(env.address, 0)
    first = await env.read(now=True)
    assert first.status_code == 200, first.text
    cursor = first.json()["data"]["deltaLink"]
    assert first.json()["data"]["items"] == []
    deliver(env.address, 1)
    page = await env.read(cursor=cursor)
    assert page.status_code == 200, page.text
    [item] = page.json()["data"]["items"]
    assert b"notice-1-" in base64.b64decode(item["rfc822"])
    assert "app-password" not in page.text and "app-password" not in first.text
    used = await SecretStore(env.engine).audit(env.tenant, TEAM)
    # The mail listener reads every few seconds: its reads keep the secret's time of use and leave one row a day.
    assert len([u for u in used if u.name == SECRET and u.action == "used"]) == 1, used


async def test_the_same_name_in_another_team_does_not_serve_this_team(env: Env) -> None:
    """Another team's row under the same name is that team's: the mailbox's own team holds none, so nothing is read."""
    store, now = SecretStore(env.engine), datetime.now(UTC)
    blob = await credentials().put("x", context=context_of(env.tenant, SECRET))
    await store.create(env.tenant, "team_fraud", SECRET, blob, actor="sam", at=now)
    assert await store.delete(env.tenant, TEAM, SECRET, actor="sam", at=now)
    r = await env.read(now=True)
    assert r.status_code == 403 and r.json()["error"]["code"] == "secret_refused", r.text


async def test_plain_imap_is_refused_outside_dev(engine: AsyncEngine, tenant: str) -> None:
    app = app_for(engine, environment="production")
    conn = {"address": "a@bank.example", "provider": "imap", "host": HOST, "tls": False, "passwordSecret": SECRET}
    async with client(app) as c:
        r = await c.post("/v1/mailboxes/read", json={"connection": conn, "now": True}, headers=headers(tenant))
    assert r.status_code == 422 and r.json()["error"]["code"] == "plain_imap_refused", r.text


async def test_test_connection_reports_the_newest_message_or_the_step_that_failed(env: Env) -> None:
    deliver(env.address, 3)
    r = await env.post("test")
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["ok"] is True and d["newest"]["subject"] == "Notice 3" and {s["state"] for s in d["steps"]} == {"done"}
    # A person's Test connection is a use of the secret, audited as one (the listener's polls are not).
    used = await SecretStore(env.engine).audit(env.tenant, TEAM)
    assert [u for u in used if u.name == SECRET and u.action == "used"], used
    env.connection["host"] = "mail.elsewhere.test"
    d = (await env.post("test")).json()["data"]
    assert d["ok"] is False and [s["state"] for s in d["steps"]] == ["failed", "skipped", "skipped"]
    assert "mail.elsewhere.test is not an allowed address yet" in d["error"]


class ImapDoor(socketserver.ThreadingTCPServer):
    """An IMAP server that answers every LOGIN with `answer`, or hangs up on it when there is none."""

    daemon_threads = True

    def __init__(self, answer: bytes | None) -> None:
        super().__init__((private_address(), 0), ImapDoorSession)
        self.answer = answer


class ImapDoorSession(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        door = self.server
        assert isinstance(door, ImapDoor)
        self.wfile.write(b"* OK ready\r\n")
        for line in self.rfile:
            tag, verb = line.split()[:2]
            if verb.upper() == b"LOGIN":
                if door.answer is None:
                    return
                self.wfile.write(tag + b" " + door.answer + b"\r\n")
            else:
                self.wfile.write(b"* CAPABILITY IMAP4rev1\r\n" + tag + b" OK done\r\n")


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (b"NO [AUTHENTICATIONFAILED] Invalid credentials", "mailbox_sign_in_refused"),
        (b"NO LOGIN failed", "mailbox_sign_in_refused"),
        (b"NO Too many failed login attempts", "mailbox_sign_in_refused"),
        (b"NO [UNAVAILABLE] Try again later", "mailbox_unreachable"),
        (b"NO [ALERT] Too many simultaneous connections. (Failure)", "mailbox_unreachable"),
        (None, "mailbox_unreachable"),
    ],
    ids=["wrong password", "no reason given", "too many attempts", "server busy", "too many connections", "hung up"],
)
async def test_only_a_refused_password_reads_as_a_refused_sign_in(
    engine: AsyncEngine, tenant: str, answer: bytes | None, code: str
) -> None:
    now, store = datetime.now(UTC), EgressStore(engine)
    await store.add(tenant, "host", HOST, actor="test", note="", at=now)
    await store.add(tenant, "range", f"{private_address()}/32", actor="test", note="", at=now)
    blob = await credentials().put("app-password", context=context_of(tenant, SECRET))
    await SecretStore(engine).create(tenant, TEAM, SECRET, blob, actor="sam", at=now)
    with ImapDoor(answer) as door:
        threading.Thread(target=door.serve_forever, daemon=True).start()
        app = app_for(engine, port=int(door.server_address[1]))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tools") as c:
            r = await Env(c, tenant, "intake@bank.example", engine).read(now=True)
        door.shutdown()
    assert (r.status_code, r.json()["error"]["code"]) == (422, code), r.text


# (name, route, body beside the connection, change to the connection, headers, status, reply data or error code)
REFUSALS: list[tuple[str, str, dict[str, Any], dict[str, Any], str, int, str]] = [
    ("unknown field", "read", {"now": True, "extra": 1}, {}, "ops", 400, "validation_failed"),
    ("unknown connection field", "read", {"now": True}, {"color": "red"}, "ops", 400, "validation_failed"),
    ("wait without cursor", "wait", {}, {}, "ops", 400, "validation_failed"),
    ("another team's secret", "read", {"now": True}, {}, "fraud", 403, "secret_refused"),
    ("host off the allow-list", "read", {"now": True}, {"host": "mail.elsewhere.test"}, "ops", 403, "egress_denied"),
    ("no deployments:run", "read", {"now": True}, {}, "viewer", 403, "scope_required"),
    # A token of no team passes the cell and then finds no secret of its own.
    ("token of no team", "read", {"now": True}, {}, "no team", 403, "secret_refused"),
    ("another tenant", "read", {"now": True}, {}, "other tenant", 403, "egress_denied"),
    ("no host", "read", {"now": True}, {"host": None}, "ops", 422, "mailbox_incomplete"),
    ("Microsoft 365 unserved", "read", {"now": True}, {"provider": "graph"}, "ops", 422, "graph_unavailable"),
]


async def test_mailbox_routes_answer_and_refuse_as_pinned(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every route's reply, and each refusal's status and code; no database connection is held while the mailbox is
    dialled, since a mailbox can take seconds to answer."""
    tokens = {
        "ops": headers(env.tenant),
        "fraud": headers(env.tenant, team="team_fraud"),
        "viewer": headers(env.tenant, scopes=["tools:view"]),
        "no team": headers(env.tenant, team=None),
        "other tenant": headers(f"{env.tenant}_other"),
    }
    held: list[int] = []
    with held_by_request(httpx.ASGITransport) as holds:

        def watched(connect: Any, folder: str) -> Any:
            def dial() -> Any:
                held.append(holds())
                return connect()

            return ImapMailSource(dial, folder)

        monkeypatch.setattr(mailboxes, "ImapMailSource", watched)
        answered: dict[str, tuple[int, str]] = {}
        for name, route, body, change, who, *_ in REFUSALS:
            env.connection = {**_base(env), **change}
            r = await env.post(route, headers=tokens[who], **body)
            answered[name] = (r.status_code, r.json()["error"]["code"])
        assert answered == {name: (status, code) for name, *_, status, code in REFUSALS}, answered

        env.connection = _base(env)
        deliver(env.address, 7)
        first = (await env.read(now=True)).json()
        cursor = first["data"]["deltaLink"]
        assert first == {"success": True, "data": {"items": [], "nextLink": None, "deltaLink": cursor}}, first
        waited = (await env.post("wait", cursor=cursor, seconds=0.2)).json()
        assert waited == {"success": True, "data": {"changed": False}}, waited
        tested = (await env.post("test")).json()
        steps = ["Use the password secret and the allowed host", "Sign in", "Read inbox without marking anything read"]
        newest = tested["data"]["newest"]
        assert newest["subject"] == "Notice 7", tested
        assert tested == {
            "success": True,
            "data": {
                "ok": True,
                "steps": [{"title": t, "state": "done"} for t in steps],
                "newest": newest,
                "error": None,
            },
        }, tested
        env.connection = {**_base(env), "host": "mail.elsewhere.test"}
        refused = (await env.post("test")).json()["data"]
        assert refused == {
            "ok": False,
            "steps": [{"title": t, "state": s} for t, s in zip(steps, ["failed", "skipped", "skipped"], strict=True)],
            "newest": None,
            "error": refused["error"],
        }, refused
    assert held and set(held) == {0}, held


def _base(env: Env) -> dict[str, Any]:
    return {
        "address": env.address,
        "provider": "imap",
        "host": HOST,
        "port": 143,
        "tls": False,
        "passwordSecret": SECRET,
    }
