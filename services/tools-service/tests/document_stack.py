"""tools-service and files-service as an install runs them, for the document tools' tests: each its own process on its
own port, reaching the other over HTTP with signed tokens, so no test names how one is wired to the other.

`Edge` stands in for everything outside the two: platform-service (people's keys, acting-for tokens, team rules),
documents-service (test_file_tools' fake) and agents-service (takes events). files-service is reached through it, so a
test can see what tools-service sent it and for whom, lose the reply to an item files-service has already made, or
have it fail to read one."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from ops_access.catalogue import Grant, encode_grid
from ops_identity.testing import TEST_TOKEN_TTL_S, service_token
from ops_policy import Ed25519Signer, input_hash, mint
from ops_policy.approval import Binding, mint_approval
from ops_policy.tokens import claims_of
from ops_service_kit.settings import Settings

from .conftest import OPA_URL, REVIEW_KEY
from .test_file_tools import FakeDocuments

SERVICES = Path(__file__).resolve().parents[2]
TEAM, OTHER_TEAM = "team_ops", "team_retail"
WRITTEN = "/v1/files/written"
DOCUMENT_TOOLS = ("create_document", "view_document", "edit_document", "find_templates", "save_as_template")
# The pieces of an item made with none named: two headings, each with a line of text under it.
PIECES: list[dict[str, Any]] = [
    {"kind": "heading", "level": 2, "text": "Cash"},
    {"kind": "text", "text": "Cash is 12% of the portfolio."},
    {"kind": "heading", "level": 2, "text": "Next"},
    {"kind": "text", "text": "We will look at this again in March."},
]
RUN: list[Grant] = [("tools", "run", "all"), ("tools", "view", "all")]
VIEW: Grant = ("files", "view", "all")
CREATE: Grant = ("files", "create", "all")
DELETE: Grant = ("files", "delete", "all")
OWN: list[Grant] = [("written", "view", "own"), ("written", "edit", "own")]
# What each person may do in their team. `clerk` only chats; `reader` may open the team's files and make none;
# `keeper` may delete them; `publisher` adds the team's templates.
GRIDS: dict[str, list[Grant]] = {
    "writer": [*RUN, VIEW, CREATE, *OWN, ("written", "create", "all"), ("written", "delete", "own")],
    "reader": [*RUN, VIEW, ("written", "view", "own")],
    "clerk": RUN,
    "keeper": [VIEW, DELETE],
    "publisher": [*RUN, VIEW, *OWN, ("written", "create", "all"), ("documents", "publish", "all")],
}
PEOPLE = Ed25519Signer.generate("platform-test-1")
SIGNERS = {name: Ed25519Signer.generate(f"svc-{name}-1") for name in ("agents", "tools", "files")}


_REMOVE = """
import asyncio, os, sys
from sqlalchemy.ext.asyncio import create_async_engine
from ops_files.store import FilesStore
from ops_store import isolation

async def go(tenant, team, doc):
    engine = create_async_engine(os.environ["OPS_DATABASE_URL"])
    with isolation.scope(tenant, team):
        await FilesStore(engine).remove(doc)
    await engine.dispose()

asyncio.run(go(*sys.argv[1:]))
"""


def email(who: str) -> str:
    return f"{who}@bank.test"


def person_token(who: str, tenant: str, team: str, *, audience: str, act: str | None = None) -> str:
    """A person's token as platform-service signs it: their session, or an acting-for token for the service `act`."""
    claims: dict[str, Any] = {
        "sub": f"usr_{who}",
        "email": email(who),
        "name": who,
        "tenant_id": tenant,
        "aud": audience,
        "perm_version": 1,
        "roles": {team: who},
        "access": {team: [who]},
        "grids": {who: encode_grid(GRIDS[who])},
    }
    claims |= {"kind": "acting_for", "team_id": team, "act": {"sub": act}} if act else {"team_ids": [team]}
    return mint(claims, PEOPLE, ttl_s=TEST_TOKEN_TTL_S)


@dataclass(frozen=True)
class Sent:
    """One request tools-service sent files-service: its JSON body, its Idempotency-Key, and the claims of the person
    token it carried (empty when it carried none)."""

    method: str
    path: str
    body: Any
    key: str | None
    person: dict[str, Any]


@dataclass
class Edge:
    documents: FakeDocuments = field(default_factory=FakeDocuments)
    files_url: str = ""
    # How many more new items lose their reply after files-service has made them.
    lose_replies: int = 0
    # What an item's read is answered instead of the item: this status, or nothing at all for 0.
    failed_read: int | None = None
    # Each call tools-service sent files-service.
    sent: list[Sent] = field(default_factory=list[Sent])

    @property
    def asked(self) -> list[tuple[str, str]]:
        return [(s.method, s.path) for s in self.sent]

    def answer(self, request: httpx.Request) -> httpx.Response | None:
        """The reply to one request; None hangs up without one."""
        path = request.url.path
        if path.startswith("/v1/files"):
            proof = request.headers.get("X-Acting-For")
            content_type = request.headers.get("Content-Type", "")
            self.sent.append(
                Sent(
                    request.method,
                    path,
                    json.loads(request.content) if request.content and "json" in content_type else None,
                    request.headers.get("Idempotency-Key"),
                    claims_of(proof) if proof else {},
                )
            )
            if self.failed_read is not None and request.method == "GET" and path.startswith(f"{WRITTEN}/"):
                failed = {"success": False, "error": {"code": "internal", "message": "Internal error"}}
                return httpx.Response(self.failed_read, json=failed) if self.failed_read else None
            headers = {k: v for k, v in request.headers.items() if k not in ("host", "content-length")}
            target = f"{self.files_url}{request.url.raw_path.decode()}"
            reply = httpx.request(request.method, target, headers=headers, content=request.content, timeout=20)
            if request.method == "POST" and path == WRITTEN and reply.is_success and self.lose_replies:
                self.lose_replies -= 1
                return None
            return reply
        if path.startswith(("/v1/documents", "/v1/document-types")):
            return self.documents.handle(request)
        if path == "/.well-known/jwks.json":
            return httpx.Response(200, json={"keys": [PEOPLE.verifier("").public_jwk()]})
        return httpx.Response(200, json={"success": True, "data": self._platform(path, request)})

    def _platform(self, path: str, request: httpx.Request) -> dict[str, Any]:
        body = json.loads(request.content or b"{}")
        if path == "/v1/permission-version":
            return {"permissionVersion": 1}
        if path == "/v1/acting-for-tokens":
            service = claims_of(request.headers["Authorization"].removeprefix("Bearer "))
            who = str(body["email"]).split("@")[0]
            audience = body.get("audience", "tools")
            made = person_token(who, service["tenant_id"], service["team_id"], audience=audience, act=service["sub"])
            return {"token": made, "expiresAt": time.time() + 60}
        # A team that saved no rule of its own, and an event taken.
        return {"key": path.rsplit("/", 1)[-1], "value": {}}


@dataclass(frozen=True)
class Answer:
    """What the caller of one tool call is told: `said` is the tool's output, or the refusal's error."""

    ok: bool
    said: dict[str, Any]

    @property
    def text(self) -> str:
        return json.dumps(self.said, ensure_ascii=False)

    def holding(self, name: str) -> dict[str, Any]:
        """The object that carries `name`, at any depth: a refusal's details sit beside its message or under it."""
        todo: list[Any] = [self.said]
        while todo:
            at = todo.pop(0)
            if isinstance(at, dict):
                held = cast(dict[str, Any], at)
                if name in held:
                    return held
                todo += held.values()
            elif isinstance(at, list):
                todo += cast(list[Any], at)
        pytest.fail(f"the answer carries no {name}: {self.text[:300]}")


@dataclass
class Stack:
    edge: Edge
    tools_url: str
    files_url: str
    # The (tenant, team) pairs whose tools were listed.
    listed: set[tuple[str, str]] = field(default_factory=set[tuple[str, str]])

    def call(
        self,
        tenant: str,
        tool: str,
        arguments: dict[str, Any],
        *,
        who: str | None = "writer",
        team: str = TEAM,
        thread: str = "thr_review",
        turn: str | None = "turn_1",
        run: str | None = "run_1",
        step: int = 1,
        message: str | None = None,
        nth: int | None = None,
        only: dict[str, Any] | None = None,
        confirmed: bool = False,
    ) -> Answer:
        """One tool call as agents-service sends it from a chat turn: `who` asked, or nobody (a schedule's run). A
        document tool call names its turn and run in runContext; `turn` None leaves both out, and the key still
        names one. A new
        item also names the person's message it answers and which of the reply's new items it is, from 1; left out
        when None, as an agents-service from before these fields sends it. `confirmed` carries the person's yes
        from the chat's card, as agents-service sends it once they approved."""
        token = service_token(
            SIGNERS["agents"], service="agents", audience="tools", tenant_id=tenant, team_id=team, scopes=["tools:view"]
        )
        headers = {"Authorization": f"Bearer {token}"}
        if (tenant, team) not in self.listed:
            # An agent is granted tools from this list, and a new team's built-in apps are written on its first one.
            listed = httpx.get(f"{self.tools_url}/v1/grantable-operations", headers=headers, timeout=30)
            assert listed.is_success, listed.text
            self.listed.add((tenant, team))
        if who is not None:
            headers["X-Acting-For"] = person_token(who, tenant, team, audience="tools", act="service:agents")
        # The key names the turn, the thread and the step, as graphs/metering.turn_ids and the agent kernel build it.
        key = f"{turn or 'turn_1'}:{thread}:agent:{step}:0:{tenant}"
        named = {"turn": turn, "run": run} if tool in DOCUMENT_TOOLS and turn is not None else {}
        asked = {k: v for k, v in (("message", message), ("nth", nth), ("only", only)) if v is not None}
        body = {
            "tool": tool,
            "input": arguments,
            "key": key,
            "runContext": {"thread": thread, "step": key, "act": "agent:documents", **named, **asked},
        }
        if confirmed:
            yes = Binding(thread, key, tool, input_hash(arguments), [email(who or "nobody")])
            body["approvalToken"] = mint_approval(yes, REVIEW_KEY, ttl_s=300)
        r = httpx.post(f"{self.tools_url}/v1/calls", json=body, headers=headers, timeout=30)
        assert r.status_code < 500, r.text
        if r.is_success:
            data = r.json()["data"]
            return Answer(bool(data["ok"]), data["output"])
        return Answer(False, r.json()["error"])

    def files(
        self, tenant: str, method: str, path: str, *, who: str = "writer", team: str = TEAM, json: Any = None
    ) -> Any:
        """A person's own request to files-service, as the console sends it."""
        headers = {"Authorization": f"Bearer {person_token(who, tenant, team, audience='files')}"}
        r = httpx.request(method, f"{self.files_url}{path}", json=json, headers=headers, timeout=30)
        assert r.is_success, f"{method} {path} answered {r.status_code}: {r.text[:300]}"
        return r.json()["data"] if r.content else None

    def tools(self, tenant: str, *, team: str = TEAM) -> dict[str, dict[str, Any]]:
        """The tools an agent of the team may be granted, by name, as agents-service is given them."""
        token = service_token(
            SIGNERS["agents"], service="agents", audience="tools", tenant_id=tenant, team_id=team, scopes=["tools:view"]
        )
        listed = httpx.get(
            f"{self.tools_url}/v1/grantable-operations", headers={"Authorization": f"Bearer {token}"}, timeout=30
        )
        assert listed.is_success, listed.text
        return {tool["name"]: tool for tool in listed.json()["data"]}

    def item(
        self,
        tenant: str,
        *,
        team: str = TEAM,
        title: str = "Annual review",
        pieces: list[dict[str, Any]] | None = None,
        turn: str = "turn_0",
    ) -> dict[str, Any]:
        """A document made in an earlier turn, of PIECES when none are named, as files-service answers it: each piece
        with the id it was given."""
        body = {
            "kind": "document",
            "title": title,
            "threadId": "thr_review",
            "turnId": turn,
            "pieces": PIECES if pieces is None else pieces,
        }
        return self.files(tenant, "POST", WRITTEN, team=team, json=body)

    def typed(
        self, tenant: str, doc: str, *ops: dict[str, Any], base: int, team: str = TEAM, sitting: str = "sit_1"
    ) -> dict[str, Any]:
        """Operations sent straight to files-service by the writer's own hand, as the editor saves a sitting of
        typing."""
        body: dict[str, Any] = {"baseRevision": base, "ops": [*ops], "sittingId": sitting}
        return self.files(tenant, "POST", f"{WRITTEN}/{doc}/edits", team=team, json=body)

    def unsaved(self, tenant: str, doc: str, *ops: dict[str, Any], base: int) -> dict[str, Any]:
        """The error files-service answers the writer's own hand for operations it refuses."""
        headers = {"Authorization": f"Bearer {person_token('writer', tenant, TEAM, audience='files')}"}
        body = {"baseRevision": base, "ops": [*ops], "sittingId": "sit_1"}
        r = httpx.post(f"{self.files_url}{WRITTEN}/{doc}/edits", json=body, headers=headers, timeout=30)
        assert r.status_code == 422, f"files-service answered {r.status_code}: {r.text[:300]}"
        return r.json()["error"]

    def stored(self, tenant: str, doc: str, *, team: str = TEAM) -> dict[str, Any]:
        return self.files(tenant, "GET", f"{WRITTEN}/{doc}", team=team)

    def items(self, tenant: str) -> list[dict[str, Any]]:
        """Every written item of the writer's own."""
        return self.files(tenant, "GET", WRITTEN)["data"]

    def remove(self, tenant: str, doc: str) -> None:
        """No route deletes a written item: its rows go as the service's own delete removes them, run in a
        process of files-service, whose code no other service imports."""
        env = dict(os.environ) | {"OPS_DATABASE_URL": Settings().database_url}
        done = subprocess.run(
            [sys.executable, "-c", _REMOVE, tenant, TEAM, doc], env=env, capture_output=True, text=True, check=False
        )
        assert done.returncode == 0, done.stderr[-1500:]


def texts(doc: dict[str, Any]) -> dict[str, str]:
    """The text of each piece that has one, by the piece's id."""
    return {p["id"]: p["text"] for p in doc["pieces"] if "text" in p}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def _serving(edge: Edge) -> Generator[str]:
    class Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            content = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            request = httpx.Request(
                self.command, f"http://edge{self.path}", headers=list(self.headers.items()), content=content
            )
            reply = edge.answer(request)
            if reply is None:
                self.close_connection = True
                return
            self.send_response(reply.status_code)
            self.send_header("Content-Type", reply.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(reply.content)))
            self.end_headers()
            self.wfile.write(reply.content)

        do_GET = do_POST = do_PUT = _handle  # noqa: N815

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextmanager
def _process(module: str, port: int, env: dict[str, str], log: Path) -> Generator[str]:
    """`python -m <module>` until the block ends, once its /health answers."""
    url = f"http://127.0.0.1:{port}"
    with log.open("w") as out:
        proc = subprocess.Popen([sys.executable, "-m", module], env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 60
            while True:
                if proc.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(f"{module} does not serve ({proc.returncode}): {log.read_text()[-1500:]}")
                try:
                    if httpx.get(f"{url}/health", timeout=2).is_success:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.2)
            yield url
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


@contextmanager
def document_stack(root: Path) -> Generator[Stack]:
    """Both services on the test database, each with its own signing key and trusting only the others' public keys."""
    database = Settings().database_url
    shell = {k: v for k, v in os.environ.items() if not k.startswith("OPS_")}
    # make test migrates the tools chain; the files chain has a version table of its own in the same database.
    migrated = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=SERVICES / "files-service",
        env=shell | {"OPS_DATABASE_URL": database},
        capture_output=True,
        text=True,
        check=False,
    )
    assert migrated.returncode == 0, migrated.stderr[-1500:]
    no_plugins = root / "plugins"
    no_plugins.mkdir()
    edge = Edge()
    tools_port, files_port = _free_port(), _free_port()
    trusted = {s.kid: {"service": name, "x": s.public_jwk()["x"]} for name, s in SIGNERS.items()}

    def env(service: str, edge_url: str) -> dict[str, str]:
        others = ("AGENTS", "DOCUMENTS", "FILES", "PLATFORM", "PLATFORM_INTERNAL", "TOOLS")
        return shell | {
            "OPS_ENVIRONMENT": "test",
            "OPS_AUTH_MODE": "platform",
            "OPS_DATABASE_URL": database,
            "OPS_SECRETS_KEY": "ab" * 32,
            "OPS_REVIEW_KEY": REVIEW_KEY,
            "OPS_SERVICE_SIGNING_KEY": SIGNERS[service].private_text(),
            "OPS_SERVICE_SIGNING_KID": SIGNERS[service].kid,
            "OPS_SERVICE_PUBLIC_KEYS": json.dumps(trusted),
            "OPS_OPA_URL": OPA_URL,
            "OPS_PLUGINS_DIR": str(no_plugins),
            "OPS_BUILTIN_PLUGINS_DIR": str(no_plugins),
            "OPS_FILES_DIR": str(root / "files"),
            "OPS_FILES_SCANNING": "eicar",
            "OPS_GATEWAY_PORT": str(tools_port),
            "OPS_FILES_PORT": str(files_port),
            **{f"OPS_{name}_URL": edge_url for name in others},
        }

    with (
        _serving(edge) as edge_url,
        _process("ops_files", files_port, env("files", edge_url), root / "files.log") as files_url,
        _process("ops_tools", tools_port, env("tools", edge_url), root / "tools.log") as tools_url,
    ):
        edge.files_url = files_url
        yield Stack(edge, tools_url, files_url)
