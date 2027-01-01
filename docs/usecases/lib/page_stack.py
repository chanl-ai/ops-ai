"""The stack a use case page runs against (packages/usecase-runner/src/page.ts). Starts the services the page's Details
row names on the run's ports and database, writes a saved sign-in file with one profile per person on the page, prints
READY, and stops everything when the runner closes stdin. The page's code reads that file through OPS_CONFIG, as it
would read a developer's own profile."""

from __future__ import annotations

import argparse
import json
import signal
import subprocess
import sys
import tempfile
import threading
import uuid
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
from usecase_harness import local_url, in_team, dev_user, ROOT, fake_openai, kb, models

RERANK_RULES = ROOT / "services/kb-service/tests/fixtures/rerank-and-rewrite-fake-openai"
# The demo fake OpenAI's rules, which hold the ones generated for the loan packet (loan_packet_rules.py).
DEMO_RULES = ROOT / "services/models-service/seed/demo-fake-openai"
# What the team's model answers for the documents a page's services row names; the loan packet's are the demo's.
READ_RULES = {
    "loan packet": DEMO_RULES,
    "offer letters": ROOT / "services/documents-service/tests/fixtures/offer-letters-fake-model",
}


PEOPLE = {
    "priya": "p.shah@harborpine.example",
    "james": "j.richardson@harborpine.example",
    "wanjiru": "w.kamau@harborpine.example",
}
WORKFLOW = """
schemaVersion: 2
id: case_update
name: Case update
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Request}
  - id: update
    type: ops.action.tool
    typeVersion: 1
    name: Update the case
    parameters: {operation: update_case, input: {status: "$.input.status"}}
  - {id: updated, type: ops.flow.end, typeVersion: 1, name: Updated, parameters: {outcome: updated}}
  - {id: refused, type: ops.flow.end, typeVersion: 1, name: Refused, parameters: {outcome: refused}}
  - {id: failed, type: ops.flow.end, typeVersion: 1, name: Failed, parameters: {outcome: failed}}
connections:
  - {from: {node: start, port: payload}, to: {node: update, port: in}}
  - {from: {node: update, port: ok}, to: {node: updated, port: in}}
  - {from: {node: update, port: refused}, to: {node: refused, port: in}}
  - {from: {node: update, port: error}, to: {node: failed, port: in}}
"""


@contextmanager
def _worker(
    auth: dict[str, str], gateway: str, models_url: str | None = None, extra: dict[str, str] | None = None
) -> Generator[None]:
    """One worker on the run's database and gateway, so a run goes on after a person connects. With `models_url` its AI
    and agent steps call models-service with agents-service's key; without it they fail with "no model configured"."""
    from usecase_harness import AGENTS_DIR, LOG_DIR, _env, pg_url  # pyright: ignore[reportPrivateUsage]

    env = _env() | auth | {"OPS_DATABASE_URL": pg_url(), "OPS_GATEWAY_URL": gateway, "OPS_ENGINE_POLL_SECONDS": "0.2"}
    if models_url:
        # bank-standard is one of the aliases models() seeds on the scripted model; there is no "default" there.
        env |= {"OPS_MODELS_URL": models_url, "OPS_MODELS_KEY": "mk_dev_agents", "OPS_MODEL_ALIAS": "bank-standard"}
    env |= extra or {}
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with (LOG_DIR / "worker-page.log").open("ab") as fh:
        proc = subprocess.Popen(
            ["uv", "run", "python", "-m", "ops_agents.api.worker"], cwd=AGENTS_DIR, env=env, stdout=fh, stderr=fh
        )
    try:
        yield
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


@contextmanager
def _browser(sf: dict[str, Any]) -> Generator[str]:
    """A stand-in for the person's browser, so a page can finish a sign-in without one. POST /sign-in {url, as} opens the
    sign-in address at the fake Salesforce as that account and answers with the state and code the browser would come
    back with; GET /editors lists who the fake Salesforce has recorded as having edited the case."""

    class Handler(BaseHTTPRequestHandler):
        def _send(self, body: Any) -> None:
            raw = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            self._send([e["by"] for e in sf["fake"].state()["edits"]])

        def do_POST(self) -> None:
            asked = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
            self._send(sf["sign_in"](asked.get("url", ""), asked.get("as", "")))

        def log_message(self, *_: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()


def _tools_stack(stack: ExitStack, names: list[str]) -> dict[str, dict[str, Any]]:
    """The tools stack: platform-service signing the page's people in, tools-service and agents-service verifying its
    tokens, a worker, and a fake Salesforce. The team has listed Salesforce's hosts, added the app so each person signs
    in as themselves, published its update tool and a workflow that calls it. Nobody has connected yet. One profile per
    person, each with that person's own tokens."""
    from fake_salesforce import WRITE_SCOPE, salesforce
    from usecase_harness import (
        AGENTS_PORT,
        PLATFORM_INTERNAL_PORT,
        PLATFORM_PORT,
        TOOLS_PORT,
        agents,
        approve_tool_review,
        bearer,
        data,
        platform,
        signed_in,
        tools,
    )

    auth = {
        "OPS_AUTH_MODE": "platform",
        "OPS_PLATFORM_URL": local_url(PLATFORM_PORT),
        "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
    }
    gateway = local_url(TOOLS_PORT)
    sf = stack.enter_context(salesforce())
    api, _inner = stack.enter_context(platform())
    stack.enter_context(
        tools(
            {
                **sf["settings"],
                **auth,
                "OPS_AGENTS_URL": local_url(AGENTS_PORT),
                "OPS_CONSOLE_URL": "https://console.kestrel.test",
            }
        )
    )
    agents_api = stack.enter_context(agents(gateway_url=gateway, env=auth))
    sessions = {n: signed_in(api, PEOPLE[n]) for n in names if n in PEOPLE}
    priya = bearer(sessions.get("priya") or signed_in(api, PEOPLE["priya"]), "team_ops")
    sam = bearer(signed_in(api, "s.adeyemi@harborpine.example"), "team_security")
    nadia = bearer(signed_in(api, "n.petrov@harborpine.example"), "team_security")
    gw = stack.enter_context(httpx.Client(base_url=gateway, headers=priya, timeout=30))

    def need(label: str, res: httpx.Response, ok: tuple[int, ...] = (200, 201)) -> dict[str, Any]:
        if res.status_code not in ok:
            raise SystemExit(f"the stack could not {label}: {res.status_code} {res.text[:300]}")
        return data(res) or {}

    for host in sf["hosts"]:
        need(
            "list a host",
            gw.post("/v1/egress/hosts", json={"value": host, "note": "page"}, headers=sam),
            (200, 201, 409),
        )
    need(
        "list the range",
        gw.post("/v1/egress/ranges", json={"value": sf["range"], "note": "page"}, headers=sam),
        (200, 201, 409),
    )
    conn = need(
        "add the app",
        gw.post("/v1/apps", json={"name": "Salesforce claims", "authKind": "oauth2_auth_code", "signIn": "person"}),
    )
    settings = {
        "baseUrl": sf["api_base"],
        "authorizeUrl": sf["authorize_url"],
        "tokenUrl": sf["token_url"],
        "revokeUrl": sf["revoke_url"],
        "clientId": "ops-ai-kestrel",
        "scopes": f"openid api refresh_token {WRITE_SCOPE}",
        "testPath": "/services/oauth2/userinfo",
    }
    conn = need(
        "set its OAuth app",
        gw.patch(
            f"/v1/apps/{conn['id']}/accounts/{conn['id']}",
            json={
                "revision": conn.get("revision"),
                "settings": settings,
                "secretValues": {"clientSecret": "kestrel-connected-app-secret"},
            },
        ),
    )
    module = need(
        "make the module",
        gw.post(
            "/v1/tool-modules",
            json={
                "name": "salesforce-cases",
                "displayName": "Salesforce cases",
                "system": "Salesforce",
                "type": "http",
                "endpoint": "",
                "connectionId": conn["id"],
                "http": {
                    "name": "update_case",
                    "description": "Update a Salesforce case's status",
                    "access": "write",
                    "method": "PATCH",
                    "url": sf["case_url"],
                    "body": '{"Status": {{status}}}',
                },
            },
        ),
    )
    op = (module.get("operations") or [{}])[0]
    gw.patch(f"/v1/tool-modules/{module['id']}/operations/{op.get('id')}", json={"requiresApproval": False})
    gw.post(f"/v1/tool-modules/{module['id']}/reviews", json={"note": "page"})
    published = approve_tool_review(gw, str(module["id"]), nadia)
    need(
        "scope the operation",
        gw.patch(f"/v1/tool-modules/{published.get('id')}/operations/{op.get('id')}", json={"scopes": [WRITE_SCOPE]}),
    )
    need(
        "define the workflow",
        agents_api.post("/v1/workflows/definitions", json={"yaml": WORKFLOW}, headers=priya),
        (201,),
    )
    live = need(
        "publish the workflow",
        agents_api.post("/v1/workflows/definitions/case_update/publish-requests", json={}, headers=priya),
        (200, 201),
    )
    if live.get("status") != "approved":
        raise SystemExit(f"the workflow did not go live: {live}")
    stack.enter_context(_worker(auth, gateway))
    services = {
        "tools": gateway,
        "agents": local_url(AGENTS_PORT),
        "platform": local_url(PLATFORM_PORT),
        "browser": stack.enter_context(_browser(sf)),
    }
    return {
        n: {
            "baseUrl": local_url(PLATFORM_PORT),
            "team": "team_ops",
            "services": services,
            "accessToken": s.get("token"),
            "refreshToken": s.get("refreshToken"),
        }
        for n, s in sessions.items()
    }


def _bank_stack(stack: ExitStack, names: list[str]) -> dict[str, dict[str, Any]]:
    """The bank stack: platform-service signing people in, tools-service and agents-service (on the scripted model, with
    the dev seed's Branch Concierge) verifying its tokens, and the core-banking fake serving as api.bank.test. Nothing
    is allowed, stored or imported yet: the page does that. One profile per person, in the team the page needs them in."""
    from usecase_harness import (
        AGENTS_PORT,
        PLATFORM_INTERNAL_PORT,
        PLATFORM_PORT,
        TOOLS_PORT,
        agents,
        core_bank,
        platform,
        security_admin_on_ops,
        signed_in,
        tools,
    )

    people = {
        "builder": ("j.richardson@harborpine.example", "team_ops"),
        "approver": ("m.okafor@harborpine.example", "team_ops"),
        "security": ("s.adeyemi@harborpine.example", "team_security"),
        # Only a Security admin or an Admin of the team stores its secrets; Priya is the team's admin.
        "priya": ("p.shah@harborpine.example", "team_ops"),
    }
    auth = {
        "OPS_AUTH_MODE": "platform",
        "OPS_PLATFORM_URL": local_url(PLATFORM_PORT),
        "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
    }
    api, _inner = stack.enter_context(platform())
    bank = stack.enter_context(core_bank())
    stack.enter_context(tools({**bank["settings"], **auth, "OPS_AGENTS_URL": local_url(AGENTS_PORT)}))
    stack.enter_context(agents(gateway_url=local_url(TOOLS_PORT), env=auth))
    services = {
        "tools": local_url(TOOLS_PORT),
        "agents": local_url(AGENTS_PORT),
        "platform": local_url(PLATFORM_PORT),
    }
    # Team-wide policies are changed by a Security admin who is a member of the team: Priya invites Sam to team_ops.
    security_admin_on_ops(api)
    out: dict[str, dict[str, Any]] = {}
    for name in (n for n in names if n in people):
        email, team = people[name]
        session = signed_in(api, email)
        out[name] = {
            "baseUrl": local_url(PLATFORM_PORT),
            "team": team,
            "services": services,
            "accessToken": session.get("token"),
            "refreshToken": session.get("refreshToken"),
            # The private range the bank serves on, which the Security admin lists beside its host.
            "bankRange": bank["range"],
        }
    return out


def _agent_step_stack(stack: ExitStack, names: list[str]) -> dict[str, dict[str, Any]]:
    """The stack of the agent-step pages (agent_step_stack.py): a published agent that holds a bank write needing
    approval, a workflow worker, and the builder and the approver signed in to Operations."""
    from agent_step_stack import agent_step_stack
    from usecase_harness import AGENTS_PORT, PLATFORM_PORT, TOOLS_PORT, signed_in

    s = stack.enter_context(agent_step_stack("page"))
    people = {"builder": "j.richardson@harborpine.example", "approver": "m.okafor@harborpine.example"}
    services = {
        "platform": f"http://127.0.0.1:{PLATFORM_PORT}",
        "tools": f"http://127.0.0.1:{TOOLS_PORT}",
        "agents": f"http://127.0.0.1:{AGENTS_PORT}",
    }
    out: dict[str, dict[str, Any]] = {}
    for name in (n for n in names if n in people):
        session = signed_in(s.accounts, people[name])
        out[name] = {
            "baseUrl": f"http://127.0.0.1:{PLATFORM_PORT}",
            "team": "team_ops",
            "services": services,
            "accessToken": session.get("token"),
            "refreshToken": session.get("refreshToken"),
        }
    return out


def _extract_alias(api: Any, models_url: str, signed_in: Any, admin: str) -> None:
    """The install's `extract` alias on the scripted model: extraction asks for it and falls back to `default`, which
    a scripted stack without the fake OpenAI does not have. Install aliases are the install owner's (the platform
    role), as on Settings, Models."""
    from api_as import team_of  # scripts/ is on the path only from _platform_stack

    session = signed_in(api, admin)
    token, team = session.get("token"), team_of(session.get("principal") or {}) or "team_ops"
    body = {
        "name": "extract",
        "providerId": "prov_install_scripted",
        "modelId": "scripted-standard",
        "clearedSensitivity": "confidential",
        "inputPerMillion": "1.25",
        "outputPerMillion": "10",
    }
    headers = {"Authorization": f"Bearer {token}", "X-Team-Id": team}
    with httpx.Client(base_url=models_url, timeout=30) as m:
        made = m.post("/v1/models/aliases?scope=install", json=body, headers=headers)
    if made.status_code not in (201, 409):
        raise SystemExit(f"page_stack: the extract alias was refused: {made.status_code} {made.text[:300]}")


def _loan_packet(work: Path) -> None:
    """The generated loan packet (one page per document at its smallest) as `loan-packet.pdf` in the work folder, where
    a page's code reads it as a person reads a file from their own folder. The demo rules answer this packet's pages
    only, so a page that names no loan packet never reaches them."""
    sys.path.insert(0, str(ROOT / "services" / "documents-service" / "scripts"))
    from make_loan_packet import build  # pyright: ignore[reportMissingImports]

    # Files keeps one copy of the same bytes and a split belongs to its file, so identical bytes would hand a run on a
    # reused database the split an earlier run moved pages in. A note after the PDF's end marker, which readers
    # ignore, gives each run its own file.
    (work / "loan-packet.pdf").write_bytes(build(small=True).pdf + f"\n% {uuid.uuid4().hex}\n".encode())


def _platform_stack(
    stack: ExitStack,
    names: list[str],
    worker: bool = False,
    files_dir: Path | None = None,
    read_rules: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """The services the real stack runs, for a page whose row names no stack of its own: platform-service signing the
    page's people in, models-service, tools-service and agents-service (on the scripted model, gateway to that
    tools-service), each verifying platform tokens. A ui script gets the same from the harness
    (packages/usecase-runner/src/harness.ts resolveStack). Each profile is a dev role or a seeded person
    (scripts/api_as.py email_for), acting in that person's own team with their own tokens. With `files_dir`,
    files-service (scanning inline) and documents-service too, so a page can upload a file and a worker's Extract
    from file can read it; the install gets an `extract` alias on the scripted model, as extraction asks for that."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from api_as import Refused, email_for, team_of  # scripts/ is on the path only from here
    from usecase_harness import (
        AGENTS_PORT,
        MODELS_PORT,
        PLATFORM_INTERNAL_PORT,
        PLATFORM_PORT,
        TOOLS_PORT,
        agents,
        documents,
        files,
        free_port,
        models,
        platform,
        signed_in,
        tools,
    )

    try:
        emails = {n: email_for(n) for n in names}
    except Refused as e:
        raise SystemExit(f"page_stack: a profile on the page names nobody: {e}") from e
    auth = {
        "OPS_AUTH_MODE": "platform",
        "OPS_PLATFORM_URL": local_url(PLATFORM_PORT),
        "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
    }
    gateway = local_url(TOOLS_PORT)
    api, _inner = stack.enter_context(platform())
    # A page's own documents (READ_RULES) are answered by their rules on the shared `default` alias. With them the
    # install has no `extract` alias of its own, so extraction asks `default`; the scripted `extract` alias below would
    # answer them from no rule.
    demo = stack.enter_context(fake_openai(read_rules)) if read_rules else None
    models_url = stack.enter_context(models(auth | ({"OPS_MODELS_FAKE_OPENAI_URL": demo} if demo else {})))
    stack.enter_context(tools({**auth, "OPS_AGENTS_URL": local_url(AGENTS_PORT)}))
    services = {
        "platform": local_url(PLATFORM_PORT),
        "models": local_url(MODELS_PORT),
        "tools": gateway,
        "agents": local_url(AGENTS_PORT),
    }
    stored: dict[str, str] = {}
    if files_dir is not None:
        if not demo:
            _extract_alias(api, models_url, signed_in, email_for("platform"))
        # Ports of their own: agents() starts kb() with a files-service and documents-service on the run's ports.
        kept = stack.enter_context(
            files(files_dir, scanning="eicar", agents_url=local_url(AGENTS_PORT), port=free_port())
        )
        files_url = str(kept.base_url).rstrip("/")
        read = stack.enter_context(
            documents(
                files_url, models_url=models_url, platform_url=local_url(PLATFORM_PORT), env=auth, port=free_port()
            )
        )
        stored = {"OPS_FILES_URL": files_url, "OPS_DOCUMENTS_URL": str(read.base_url).rstrip("/")}
        services |= {"files": stored["OPS_FILES_URL"], "documents": stored["OPS_DOCUMENTS_URL"]}
    stack.enter_context(agents(gateway_url=gateway, models_url=models_url, env=auth | stored))
    if worker:
        # A run started with wait goes on only while a worker takes it from the queue.
        stack.enter_context(_worker(auth, gateway, models_url, stored))
    out: dict[str, dict[str, Any]] = {}
    for name, email in emails.items():
        session = signed_in(api, email)
        out[name] = {
            "baseUrl": local_url(PLATFORM_PORT),
            "team": team_of(session.get("principal") or {}) or "team_ops",
            "services": services,
            "accessToken": session.get("token"),
            "refreshToken": session.get("refreshToken"),
        }
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--profiles", required=True)
    ap.add_argument("--services", default="")
    ns = ap.parse_args()
    # A runner stopped while the stack is starting is gone before the file exists, so the writer removes it as well.
    try:
        _run(ns)
    finally:
        Path(ns.config).unlink(missing_ok=True)


def _run(ns: argparse.Namespace) -> None:
    services: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="usecase-page-") as tmp, ExitStack() as stack:
        # Pages say which services in words; knowledge brings its files and documents services with it.
        if "SharePoint" in ns.services:
            # A team that has signed SharePoint and Confluence in, as its admin does in Apps; the page starts from there.
            from fake_sharepoint_confluence import connect
            from fake_sharepoint_confluence import stack as document_stack

            k, gw, systems = stack.enter_context(document_stack(Path(tmp)))
            done = connect(
                gw, systems, in_team("team_ops"), dev_user("Nadia Petrov", team="team_security")
            )
            if done["sharepoint"]["done"] != 200 or (done["confluence"]["health"] or {}).get("status") != "ok":
                raise SystemExit(f"the apps did not connect: {done}")
            services["kb"] = str(k.base_url).rstrip("/")
        elif "knowledge" in ns.services:
            env = None
            if "scripted chat model" in ns.services:
                # Rerank and rewrite call a chat model; the fake answers their prompts from the fixture, so no provider is called.
                fake = stack.enter_context(fake_openai(RERANK_RULES))
                models_url = stack.enter_context(models({"OPS_MODELS_FAKE_OPENAI_URL": fake}))
                # The waits are long here: the answers are scripted, and a first call on a loaded CI machine must not turn a
                # check of the order into a check of the clock. The fixture's rules answer on the shared `default` alias; a base that
                # names no queryModel would otherwise ask `bank-standard`, whose scripted model cannot score passages.
                env = {"OPS_MODELS_URL": models_url, "OPS_MODELS_KEY": "mk_dev_kb", "OPS_KB_SEARCH_WAIT_S": "60", "OPS_KB_RERANK_WAIT_S": "60", "OPS_KB_QUERY_ALIAS": "default"}
            store = stack.enter_context(kb(Path(tmp) / "files", env=env))
            services["kb"] = str(store.base_url).rstrip("/")
            services["files"] = store.files_url.rstrip("/")
        if "starters pack" in ns.services:
            from agents_stack import agents_stack

            profiles = agents_stack(
                stack, ns.profiles.split(","), "MCP" in ns.services, "fake Salesforce" in ns.services
            )
            Path(ns.config).write_text(json.dumps({"profiles": profiles, "current": next(iter(profiles))}))
            print("READY", flush=True)
            sys.stdin.read()
            return
        if "agent step" in ns.services:
            profiles = _agent_step_stack(stack, ns.profiles.split(","))
            Path(ns.config).write_text(json.dumps({"profiles": profiles, "current": next(iter(profiles))}))
            print("READY", flush=True)
            sys.stdin.read()
            return
        if "core-banking" in ns.services:
            profiles = _bank_stack(stack, ns.profiles.split(","))
            Path(ns.config).write_text(json.dumps({"profiles": profiles, "current": next(iter(profiles))}))
            print("READY", flush=True)
            sys.stdin.read()
            return
        if "Salesforce" in ns.services:
            profiles = _tools_stack(stack, ns.profiles.split(","))
            Path(ns.config).write_text(json.dumps({"profiles": profiles, "current": next(iter(profiles))}))
            print("READY", flush=True)
            sys.stdin.read()
            return
        if not services:
            profiles = _platform_stack(
                stack,
                ns.profiles.split(","),
                "workflow worker" in ns.services,
                Path(tmp) / "files" if "files" in ns.services else None,
                next((rules for name, rules in READ_RULES.items() if name in ns.services), None),
            )
            if "loan packet" in ns.services:
                _loan_packet(Path(ns.config).parent / "work")
            Path(ns.config).write_text(json.dumps({"profiles": profiles, "current": next(iter(profiles))}))
            print("READY", flush=True)
            sys.stdin.read()
            return
        # These services take the person from the team header alone, so the saved login says it holds no credential.
        profile = {"baseUrl": "http://127.0.0.1", "team": "team_ops", "anonymous": True, "services": services}
        names = ns.profiles.split(",")
        Path(ns.config).write_text(json.dumps({"profiles": dict.fromkeys(names, profile), "current": names[0]}))
        print("READY", flush=True)
        sys.stdin.read()


if __name__ == "__main__":
    main()
