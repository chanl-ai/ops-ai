"""SharePoint and Confluence for the knowledge-source use cases, served on https on this machine's private address under
the names the plugins call, with one certificate for all of them.

The fakes, the server that names them and the steps that connect a team are the stack's own
(services/tools-service/scripts/fake_apps); this module starts them inside a use case, filled with the content these
use cases read (`use_case_content`) instead of the stack's sample space. login.microsoftonline.com is
fake_token_endpoint's code sign-in for one Entra app registered with a client secret. Graph answers only a token that
endpoint issued and Confluence only the basic credential the run made, so a call that gets an answer carried the team's
sign-in. The client secret and the Confluence API token are made per run and never printed.

A sites search for FAILING_QUERY answers 503, as Graph does while SharePoint is unavailable, so a picker's error state
is the plugin's real failure path. tools-service reaches all of it as any outside system: `settings` (the CA file and
OPS_EGRESS_RESOLVE, dev only), `hosts` and `range` for Security to allow. The plugins are the built-in ones every
stack loads.

Run as a script for a Node ui use case: it prints one JSON line (the settings, hosts, range and the fakes' ids; with
--oversize also the file add_oversize puts in), then for each JSON line on stdin naming a tools-service and the headers
to act with (`{"tools": url, "admin": {...}, "security": {...}}`) it connects both apps there and prints the outcome as
one line; `"apps": ["zendesk"]` in that line names the apps to connect instead, the Zendesk help centre among them. A
line naming a change (`{"app": "zendesk", "do": "edit"}`, with `page` for one page) makes it, as `make fake-apps` does,
and prints what the fakes said. It serves until stdin closes."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
from fake_bank_https import private_address
from fake_help_site import _certificate as certificate  # pyright: ignore[reportPrivateUsage]
from fake_salesforce import _serve as serve_https  # pyright: ignore[reportPrivateUsage]
from fake_token_endpoint import TokenEndpoint

FAKE_APPS = Path(__file__).resolve().parents[3] / "services" / "tools-service" / "scripts" / "fake_apps"
sys.path.insert(0, str(FAKE_APPS.parent))
from fake_apps import sample, setup  # noqa: E402, F401 - a script folder, not a package on the path
from fake_apps.confluence import FakeConfluence  # noqa: E402
from fake_apps.graph import FakeGraph  # noqa: E402
from fake_apps.setup import CONFLUENCE_APP, SHAREPOINT_APP  # noqa: E402, F401 - read by the use cases
from fake_apps.systems import FAILING_QUERY, HOSTS, LOGIN_HOST, Refused, Systems, systems  # noqa: E402, F401

# The sites and libraries these use cases read, by the ids Graph gives them.
IDS = SimpleNamespace(
    SITE_HR="contoso.sharepoint.test,0f1a,9b2c",
    SITE_OPS="contoso.sharepoint.test,7d4e,3a6f",
    LIB_POLICIES="b!policies",
    LIB_HANDBOOK="b!handbook",
    LIB_RUNBOOKS="b!runbooks",
)
# A file the listing reports over the 25 MB a watch takes, for the run that passes --oversize: a watched folder's check
# records it as one failed file with its size. Its bytes stay small; only the size Graph reports is large.
OVERSIZE_NAME = "scanned-contracts-2026.zip"
OVERSIZE_BYTES = 31_457_280
# Under the 25 MB limit, with real bytes of that size, so a check brings it in.
MIDSIZE_NAME = "site-survey-photos.zip"
MIDSIZE_BYTES = 20_971_520


def use_case_content(graph: FakeGraph, wiki: FakeConfluence) -> None:
    """Two SharePoint sites with three libraries, and four Confluence spaces with four pages."""
    graph.add_site(IDS.SITE_HR, "Human Resources", "hr")
    graph.add_site(IDS.SITE_OPS, "Operations", "ops")
    graph.add_library(IDS.SITE_HR, IDS.LIB_POLICIES, "Policies Library")
    graph.add_library(IDS.SITE_HR, IDS.LIB_HANDBOOK, "Handbook")
    graph.add_library(IDS.SITE_OPS, IDS.LIB_RUNBOOKS, "Runbooks")
    graph.add(IDS.LIB_POLICIES, "f0", "Policies", "", is_folder=True)
    graph.add(IDS.LIB_POLICIES, "p1", "leave.md", "Policies", b"# Leave\nTwenty days a year.\n", "text/markdown")
    graph.add(IDS.LIB_POLICIES, "p2", "expenses.txt", "Policies", b"Claim within 30 days.\n")
    scan = b"%PDF-1.7\x00\xff\xfe binary"
    graph.add(IDS.LIB_POLICIES, "p3", "travel.pdf", "Policies/Archive", scan, "application/pdf")
    graph.add(IDS.LIB_HANDBOOK, "h1", "welcome.docx", "", b"PK\x03\x04 docx bytes", "application/vnd.openxmlformats")
    graph.add(IDS.LIB_RUNBOOKS, "r1", "restore.md", "Databases", b"# Restore\nSteps.\n", "text/markdown")
    wiki.add_space("ENG", "Engineering")
    wiki.add_space("HR", "People and Culture")
    wiki.add_space("~dana", "Dana Ortiz", "personal")
    wiki.add_space("LEG", "Legal")
    wiki.add("ENG", "101", "Deploys", "<p>Deploy with the pipeline.</p>", ["Handbook"])
    wiki.add("ENG", "102", "On call", "<p>Page the primary.</p>", ["Handbook"])
    wiki.add("ENG", "103", "Postmortems", "<p>Write them blameless.</p>")
    wiki.add("HR", "201", "Leave policy", "<p>Twenty days.</p>")


@contextmanager
def document_systems() -> Generator[Systems]:
    """Both fakes on https, with a Microsoft app and a Confluence API token made for this run."""
    with tempfile.TemporaryDirectory(prefix="sharepoint-confluence-") as tmp:
        cert, key = certificate(Path(tmp), *HOSTS)
        address = private_address()
        running = systems(
            TokenEndpoint(f"https://{LOGIN_HOST}"), address=address, ca_file=cert, load=use_case_content, graph_ids=IDS
        )
        server, port = serve_https(running.app(), address, cert, key)
        running.port = port
        try:
            yield running
        finally:
            server.should_exit = True


@contextmanager
def stack(folder: Path) -> Generator[tuple[Any, httpx.Client, Systems]]:
    """Both fakes, and tools-service and kb-service on the use case's ports and database with the built-in plugins:
    tools-service reaches the fakes by name, and kb-service reads each source through it."""
    from usecase_harness import TOOLS_PORT, kb, tools

    with document_systems() as running:
        reach = {**running.settings, "OPS_CONSOLE_URL": "https://console.harborpine.test"}
        kb_env = {"OPS_TOOLS_URL": f"http://127.0.0.1:{TOOLS_PORT}"}
        with tools(settings=reach) as gw, kb(folder / "files", env=kb_env) as k:
            yield k, gw, running


@contextmanager
def stack_fakes(folder: Path) -> Generator[tuple[Any, httpx.Client, httpx.Client, dict[str, Any]]]:
    """The fake apps as a dev stack runs them (`python -m fake_apps`, holding the sample space), with tools-service and
    kb-service on the use case's ports and database. Yields kb-service, tools-service, the fakes' control route and
    what it says of them (`/info`); `fake_apps.setup` connects a team from there, as `make fake-apps` does."""
    from usecase_harness import TOOLS_PORT, free_port, kb, tools, until

    port, control_port = free_port(), free_port()
    env = {**os.environ, "FAKE_APPS_PORT": str(port), "FAKE_APPS_CONTROL_PORT": str(control_port)}
    served = subprocess.Popen(
        [sys.executable, "-m", "fake_apps", str(folder / "fake-apps")], cwd=FAKE_APPS.parent, env=env
    )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{control_port}", timeout=30) as control:

            def up() -> bool:
                try:
                    return control.get("/health").status_code == 200
                except httpx.HTTPError:
                    return False

            if not until(up, 60):
                raise SystemExit("FAIL the fake apps did not start")
            info = control.get("/info").json()
            reach = {**info["settings"], "OPS_CONSOLE_URL": "https://console.harborpine.test"}
            kb_env = {"OPS_TOOLS_URL": f"http://127.0.0.1:{TOOLS_PORT}"}
            with tools(settings=reach) as gw, kb(folder / "files", env=kb_env) as k:
                yield k, gw, control, info
    finally:
        served.terminate()
        served.wait(timeout=20)


def connect(
    gw: httpx.Client,
    running: Systems,
    admin: dict[str, str],
    security: dict[str, str],
    apps: tuple[str, ...] = ("sharepoint", "confluence"),
) -> dict[str, Any]:
    """As a team sets both apps up (fake_apps.setup): Security allows the systems' hosts and private range; a team
    admin adds the team's Microsoft app, turns SharePoint on with it and signs the team in through Microsoft, then
    turns Confluence on with an account's email and API token and tests it. `apps` names the ones to connect; with
    "zendesk" in it the admin adds the team's Zendesk client and signs the team in on the help centre's own page.
    Answers each step's status and each app's account id; no credential, state or code is in the answer."""
    info = running.info()
    out: dict[str, Any] = {"allowed": setup.allow(gw, info, security)}
    if "sharepoint" in apps:
        out["sharepoint"] = {
            **setup.sharepoint(gw, info, admin),
            "tokenRequests": [
                {k: r.get(k) for k in ("grant", "accepted", "refused")} for r in running.login.token_requests
            ],
        }
    if "confluence" in apps:
        out["confluence"] = setup.confluence(gw, info, admin)
    if "zendesk" in apps:
        out["zendesk"] = setup.zendesk(gw, info, admin)
    return out


def change(running: Systems, app: str, do: str, page: str | None = None) -> dict[str, str]:
    """One change at an app between two syncs, as `make fake-apps APP= DO=` makes it: what the fakes said, or why they
    refused."""
    try:
        return {"said": running.control(app, do, page)}
    except Refused as e:
        return {"error": str(e)}


def add_oversize(running: Systems) -> str:
    """Puts OVERSIZE_NAME in the Policies Library's Policies folder; answers its item id."""
    running.graph.add(IDS.LIB_POLICIES, "p9", OVERSIZE_NAME, "Policies", b"PK\x03\x04 archive", "application/zip")
    running.graph.drives[IDS.LIB_POLICIES]["p9"].size = OVERSIZE_BYTES
    return "p9"


def add_midsize(running: Systems) -> str:
    """Puts MIDSIZE_NAME, MIDSIZE_BYTES of real bytes, in the Policies Library's Policies folder; answers its id."""
    body = b"PK\x03\x04" + bytes(MIDSIZE_BYTES - 4)
    running.graph.add(IDS.LIB_POLICIES, "p10", MIDSIZE_NAME, "Policies", body, "application/zip")
    return "p10"


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with document_systems() as running:
        g = IDS
        if "--oversize" in sys.argv[1:]:
            add_oversize(running)
        shown = {
            "settings": running.settings,
            "hosts": HOSTS,
            "range": running.range,
            "pluginPaths": [],
            "sites": {"hr": g.SITE_HR, "ops": g.SITE_OPS},
            "libraries": {"policies": g.LIB_POLICIES, "handbook": g.LIB_HANDBOOK, "runbooks": g.LIB_RUNBOOKS},
            "failingQuery": FAILING_QUERY,
            "zendesk": {"siteUrl": running.zendesk.site_url},
            **({"oversize": {"name": OVERSIZE_NAME, "size": OVERSIZE_BYTES}} if "--oversize" in sys.argv[1:] else {}),
        }
        print(json.dumps(shown), flush=True)
        for line in sys.stdin:
            if not line.strip():
                continue
            asked = json.loads(line)
            if "do" in asked:
                print(json.dumps(change(running, asked.get("app", ""), asked["do"], asked.get("page"))), flush=True)
                continue
            named = tuple(asked.get("apps") or ("sharepoint", "confluence"))
            with httpx.Client(base_url=asked["tools"], timeout=60) as client:
                print(json.dumps(connect(client, running, asked["admin"], asked["security"], named)), flush=True)
