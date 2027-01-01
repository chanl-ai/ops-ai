"""The stack uc-1310 (see a failed job and try it again from one page) runs on at every layer but ui: platform-service,
agents-service with one workflow worker, tools-service as the gateway and kb-service, each signing people in. James in
Operations and an invited builder in Card Services, with the workspace admin over both. Operations has the website
source "Fees website" (a help site this machine serves) and the workflow Refund, with one web request to a small https
server started here, which answers as told: at once, only when released, or with a 500."""

# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false

from __future__ import annotations

import json
import ssl
import tempfile
import threading
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fake_bank_https import private_address
from fake_help_site import _certificate, help_site
from usecase_harness import (
    AGENTS_PORT,
    PLATFORM_INTERNAL_PORT,
    PLATFORM_PORT,
    PLUGINS_REPO,
    TOOLS_PORT,
    agents,
    approve_tool_review,
    bearer,
    data,
    engine_worker,
    invited,
    kb,
    platform,
    signed_in,
    tools,
    until,
)

AUTH = {
    "OPS_AUTH_MODE": "platform",
    "OPS_PLATFORM_URL": f"http://127.0.0.1:{PLATFORM_PORT}",
    "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
}
JAMES, PRIYA = "j.richardson@harborpine.example", "p.shah@harborpine.example"
NADIA, SAM = "n.petrov@harborpine.example", "s.adeyemi@harborpine.example"
ADMIN = "w.kamau@harborpine.example"
B_MEMBER, B_NAME, B_TEAM = "jobs.member@harborpine.example", "Elena Marsh", "team_cards"
HOST = "refunds.harborpine.test"
OPERATION = "send_refund_1310"
# Planted in the body of the 500; no job may carry it.
REPLY_SECRET = "uc1310-account-4471-9902-not-found"
# The longest a held request waits for its release.
HELD_S = 60.0
WEB_PLUGIN = PLUGINS_REPO / "plugins" / "web" / "src" / "ops_plugin_web"


def node(nid: str, kind: str, name: str, **parameters: Any) -> dict[str, Any]:
    return {"id": nid, "type": kind, "typeVersion": 1, "name": name, "parameters": parameters}


def wire(source: str, port: str, target: str) -> dict[str, Any]:
    return {"from": {"node": source, "port": port}, "to": {"node": target, "port": "in"}}


REFUND = {
    "schemaVersion": 2,
    "id": "uc1310_refund",
    "name": "Refund",
    "nodes": [
        node("start", "ops.trigger.request", "Request"),
        node("send", "ops.action.tool", "Send the refund", operation=OPERATION, input={}),
        node("sent", "ops.flow.end", "Sent", outcome="sent"),
        node("failed", "ops.flow.end", "Not sent", outcome="not_sent", result="failed"),
    ],
    "connections": [
        wire("start", "payload", "send"),
        wire("send", "ok", "sent"),
        wire("send", "refused", "failed"),
        wire("send", "error", "failed"),
    ],
}
NOTICE = {
    "schemaVersion": 2,
    "id": "uc1310_notice",
    "name": "Card notice",
    "nodes": [node("start", "ops.trigger.request", "Request"), node("done", "ops.flow.end", "Done", outcome="done")],
    "connections": [wire("start", "payload", "done")],
}


class Refunds:
    """The system Refund calls, on this machine's private address with its own certificate."""

    def __init__(self, address: str, port: int, cert: Path) -> None:
        self.address, self.port, self.cert = address, port, cert
        self.mode = "ok"
        self.hits = 0
        # In `slow` mode a request is answered when this is set, so no check depends on how long it took.
        self.release = threading.Event()

    def hold(self) -> None:
        self.release.clear()
        self.mode = "slow"


@contextmanager
def refunds_server(folder: Path) -> Generator[Refunds]:
    cert, key = _certificate(folder, HOST)
    address = private_address()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            refunds.hits += 1
            mode = refunds.mode
            if mode == "slow":
                refunds.release.wait(HELD_S)
            body = json.dumps({"error": REPLY_SECRET} if mode == "fail" else {"sent": True}).encode()
            self.send_response(500 if mode == "fail" else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer((address, 0), Handler)
    refunds = Refunds(address, int(server.server_address[1]), cert)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield refunds
    finally:
        server.shutdown()


def need(res: httpx.Response, what: str) -> Any:
    if res.status_code >= 300:
        raise SystemExit(f"FAIL setup: {what}: {res.status_code} {res.text[:600]}")
    return data(res) if res.content else None


def web_request(gw: httpx.Client, api: httpx.Client, refunds: Refunds, people: dict[str, dict[str, str]]) -> None:
    """The web request Refund makes, published: an http module with one read, reviewed by Security, its host and
    address allowed."""
    james = people["james"]
    need(gw.post("/v1/egress/hosts", json={"value": HOST, "note": "uc-1310"}, headers=people["sam"]), "egress host")
    module = need(
        gw.post("/v1/tool-modules/blank", json={"displayName": "Refunds", "name": "refunds-1310", "type": "http"}),
        "module",
    )
    operation = {"name": OPERATION, "description": "Send a refund", "access": "read", "method": "GET"}
    operation["url"] = f"https://{HOST}/refunds"
    need(gw.post(f"/v1/tool-modules/{module['id']}/operations", json=operation), "operation")
    need(gw.post(f"/v1/tool-modules/{module['id']}/reviews", json={"note": "uc-1310"}), "module review")
    approve_tool_review(gw, module["id"], people["nadia"])
    offered = until(
        lambda: any(
            o.get("id") == OPERATION
            for o in (data(api.get(f"/v1/tools/options?search={OPERATION}", headers=james)) or {}).get("data", [])
        )
    )
    if not offered:
        raise SystemExit("FAIL setup: the operation never reached the tool directory")


def publish_workflow(api: httpx.Client, definition: dict[str, Any], headers: dict[str, str]) -> None:
    need(
        api.post("/v1/workflows/definitions", json={"yaml": json.dumps(definition)}, headers=headers),
        f"save {definition['name']}",
    )
    live = need(
        api.post(f"/v1/workflows/definitions/{definition['id']}/publish-requests", json={}, headers=headers),
        f"publish {definition['name']}",
    )
    if live.get("status") != "approved":
        raise SystemExit(f"FAIL setup: {definition['name']} is not live: {json.dumps(live)[:400]}")


def start(api: httpx.Client, workflow_id: str, headers: dict[str, str]) -> str:
    """Starts a run; the id of its job."""
    started = need(api.post("/v1/runs", json={"workflowId": workflow_id, "input": {}}, headers=headers), "run")
    return f"agents:{started['runId']}"


@dataclass(frozen=True)
class Stack:
    """The running stack: platform-service's client, kb-service's and agents-service's, the Refund system, each
    person's headers ("james", "other" of team B, "admin") and the website source's id."""

    public: httpx.Client
    api: httpx.Client
    k: Any
    refunds: Refunds
    people: dict[str, dict[str, str]]
    source_id: str


@contextmanager
def jobs_stack() -> Generator[Stack]:
    if not WEB_PLUGIN.is_dir():
        raise SystemExit(f"FAIL the website plugin is not at {WEB_PLUGIN}; set OPS_PLUGINS_REPO")
    plugins = {"OPS_PLUGIN_PATHS": json.dumps([str(WEB_PLUGIN)])}
    with tempfile.TemporaryDirectory(prefix="uc-1310-") as tmp, help_site() as site, ExitStack() as stack:
        refunds = stack.enter_context(refunds_server(Path(tmp)))
        # tools-service reaches both sites: one CA file holding both certificates, and both names mapped.
        ca = Path(tmp) / "sites.pem"
        ca.write_text(Path(site.settings["OPS_EGRESS_CA_FILE"]).read_text() + refunds.cert.read_text())
        resolve = json.loads(site.settings["OPS_EGRESS_RESOLVE"]) | {HOST: f"{refunds.address}:{refunds.port}"}
        egress = {"OPS_EGRESS_CA_FILE": str(ca), "OPS_EGRESS_RESOLVE": json.dumps(resolve)}

        public, _internal = stack.enter_context(platform())
        # The invitation moves the permissions' version, so everyone else signs in after it.
        inviting = bearer(signed_in(public, ADMIN), B_TEAM)
        member = bearer(invited(public, inviting, B_MEMBER, "builder", name=B_NAME), B_TEAM)
        james = bearer(signed_in(public, JAMES), "team_ops")
        people = {
            "james": james,
            "other": member,
            "priya": bearer(signed_in(public, PRIYA), "team_ops"),
            "nadia": bearer(signed_in(public, NADIA), "team_security"),
            "sam": bearer(signed_in(public, SAM), "team_security"),
            "admin": bearer(signed_in(public, ADMIN), "team_platform"),
        }

        agents_url = f"http://127.0.0.1:{AGENTS_PORT}"
        gateway = f"http://127.0.0.1:{TOOLS_PORT}"
        gw = stack.enter_context(tools(settings={**egress, **plugins, **AUTH, "OPS_AGENTS_URL": agents_url}))
        gw.headers.update(james)
        k = stack.enter_context(
            kb(Path(tmp) / "files", env={**plugins, **AUTH, "OPS_TOOLS_URL": gateway}, documents_env=AUTH)
        )
        api = stack.enter_context(agents(gateway_url=gateway, kb_url=str(k.base_url).rstrip("/"), env=AUTH))
        for value in (site.range, f"{refunds.address}/32"):
            # Both sites are served from this machine's one private address.
            added = gw.post("/v1/egress/ranges", json={"value": value, "note": "uc-1310"}, headers=people["sam"])
            if added.status_code not in (200, 201, 409):
                raise SystemExit(f"FAIL setup: egress range: {added.status_code} {added.text[:300]}")
        need(
            gw.post(
                "/v1/egress/hosts",
                json={"value": urlsplit(site.base).hostname, "note": "uc-1310"},
                headers=people["sam"],
            ),
            "the help site's host",
        )
        web_request(gw, api, refunds, people)
        publish_workflow(api, REFUND, james)
        need(gw.put("/v1/apps/plugin:opsai.web/team", json={"enabled": True}, headers=people["priya"]), "the web app")
        base = need(
            k.post("/v1/knowledge-bases", json={"name": "Fees", "owner": JAMES}, headers=james), "the base Fees"
        )
        values = {"start": [f"{site.base}/"], "include": ["/lending/**", "/cards/**"], "rate": 20}
        source = need(
            k.post(
                "/v1/sources",
                json={
                    "type": "tool",
                    "name": "Fees website",
                    "config": {"plugin": "opsai.web", "source": "site", "values": values},
                    "kbIds": [base["id"]],
                },
                headers=james,
            ),
            "the website source",
        )
        stack.enter_context(engine_worker("uc1310", {"OPS_GATEWAY_URL": gateway} | AUTH))
        yield Stack(public, api, k, refunds, people, source["id"])
