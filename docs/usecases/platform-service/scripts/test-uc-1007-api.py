# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1007 Record what each kind of API key reaches, api layer:
docs/usecases/platform-service/record-what-each-kind-of-api.md.

Six services (agents, tools, knowledge, files, documents and models) run in platform sign-in on this run's own database
and ports, beside platform-service, which issues the keys, and runner-service, which takes service tokens only and
starts as the harness starts it. A team admin makes a workflow and an MCP link, so the keys pinned to
them can be made, and scripts/key_reach_probe.py then makes a key of each shape, calls every route of every service
with it and writes scripts/access-baselines/key-reach.json. The script fails when the platform makes a shape it
should refuse or refuses one it should make, when the read and write key is allowed nowhere in a service, or when a
service answers nothing.

The probe runs in a child process on the repository's own environment (route_rules builds all eight apps, which the
agents-service environment this script runs in cannot import). Its service ports are set in that child's environment
only, from the clients started here: set in this process they would reach every service started after them. No model
call is made."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import httpx
from usecase_harness import (
    AGENTS_PORT,
    CONSOLE_PORT,
    PLATFORM_INTERNAL_PORT,
    PLATFORM_PORT,
    ROOT,
    TOOLS_PORT,
    agents,
    bearer,
    check,
    data,
    evidence_dir,
    files,
    finish,
    free_port,
    kb,
    models,
    platform,
    runner,
    signed_in,
    tools,
)

OWNER = "p.shah@harborpine.example"
OWNER_PASSWORD = "northfield-demo"
TEAM = "team_ops"
WORKFLOW = "Customer intake review"
LINK = "Customer intake link"
RECORDING = ROOT / "scripts" / "access-baselines" / "key-reach.json"
PROBE_TIMEOUT_S = 3000

SERVICES = ("platform", "agents", "tools", "kb", "files", "documents", "models", "runner")
# Shapes platform-service refuses to make (api_keys.py create): a key that starts an agent or a workflow needs the write
# scope, and a key for an MCP link reads only. Every other shape is made.
REFUSED = {"read/agent", "read/workflow", "read+write/mcp_link"}

PLATFORM_URL = f"http://127.0.0.1:{PLATFORM_PORT}"
TOOLS_URL = f"http://127.0.0.1:{TOOLS_PORT}"
AGENTS_URL = f"http://127.0.0.1:{AGENTS_PORT}"
AUTH = {
    "OPS_AUTH_MODE": "platform",
    "OPS_PLATFORM_URL": PLATFORM_URL,
    "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
}
# The MCP address sits behind the install flag mcp_gateway and names its public address and sign-in issuer.
MCP = {"OPS_FLAGS": "mcp_gateway", "OPS_TOOLS_PUBLIC_URL": TOOLS_URL, "OPS_PLATFORM_PUBLIC_URL": PLATFORM_URL}


def port_of(url: Any) -> int:
    return httpx.URL(str(url)).port or 0


def listed_ids(res: httpx.Response) -> list[str]:
    """The ids of a list answer's rows, the way the probe reads them to find the target a pinned key names."""
    page = data(res) if res.status_code == 200 and res.content else None
    rows = page.get("data") if isinstance(page, dict) else None
    return [str(r["id"]) for r in rows or [] if isinstance(r, dict) and r.get("id")]


def team_lists(headers: dict[str, str]) -> tuple[list[str], list[str]]:
    """The workflow ids and MCP link ids the team lists now: the two reads the probe makes for a pinned shape."""
    with httpx.Client(base_url=AGENTS_URL, headers=headers, timeout=60) as agents_api:
        workflows = listed_ids(agents_api.get("/v1/workflows", params={"pageSize": 200}))
    with httpx.Client(base_url=TOOLS_URL, headers=headers, timeout=60) as tools_api:
        links = listed_ids(tools_api.get("/v1/mcp-links", params={"pageSize": 100}))
    return workflows, links


with tempfile.TemporaryDirectory(prefix="uc-1007-") as tmp, ExitStack() as stack:
    work = Path(tmp)
    public, _ = stack.enter_context(platform(env={"OPS_TOOLS_PUBLIC_URL": TOOLS_URL}))
    runner_url = stack.enter_context(runner())
    models_url = stack.enter_context(models(AUTH))
    gateway = stack.enter_context(tools({**AUTH, **MCP, "OPS_AGENTS_URL": AGENTS_URL, "OPS_RUNNER_URL": runner_url}))
    # files-service in platform sign-in, on a port of its own: kb() starts its own in dev sign-in on the run's files
    # port, and the recording needs a files-service that verifies keys.
    store = stack.enter_context(files(work / "files", scanning="eicar", agents_url=AGENTS_URL, port=free_port()))
    # documents-service in platform sign-in comes with kb-service, which starts one beside itself.
    base = stack.enter_context(kb(work / "knowledge", agents_url=AGENTS_URL, documents_env=AUTH, env=AUTH))
    stack.enter_context(
        agents(
            gateway_url=TOOLS_URL,
            models_url=models_url,
            kb_url=str(base.base_url).rstrip("/"),
            env=AUTH | {"OPS_FILES_URL": str(store.base_url).rstrip("/"), "OPS_DOCUMENTS_URL": base.documents_url},
        )
    )
    ports = {
        "platform": port_of(public.base_url),
        "agents": AGENTS_PORT,
        "tools": port_of(gateway.base_url),
        "kb": port_of(base.base_url),
        "files": port_of(store.base_url),
        "documents": port_of(base.documents_url),
        "models": port_of(models_url),
        "runner": port_of(runner_url),
    }
    check(
        "1 all eight services are up, each on a port of its own",
        sorted(ports) == sorted(SERVICES) and len(set(ports.values())) == 8 and 0 not in ports.values(),
        ports,
    )

    # 2. The two records a pinned key names. Without them the workflow and MCP link shapes cannot be made.
    owner = bearer(signed_in(public, OWNER, OWNER_PASSWORD), TEAM)
    with httpx.Client(base_url=AGENTS_URL, headers=owner, timeout=60) as agents_api:
        made_workflow = agents_api.post("/v1/workflows", json={"name": WORKFLOW})
    workflow_id = str((data(made_workflow) or {}).get("id", "")) if made_workflow.status_code == 201 else ""
    with httpx.Client(base_url=TOOLS_URL, headers=owner, timeout=60) as tools_api:
        made_link = tools_api.post(
            "/v1/mcp-links", json={"name": LINK, "tools": [{"id": f"workflow:{workflow_id}", "label": WORKFLOW}]}
        )
    workflows_before, links_before = team_lists(owner)
    check(
        "2 the team lists the workflow a pinned key names",
        bool(workflow_id) and workflow_id in workflows_before,
        {"made": made_workflow.status_code, "listed": workflows_before[:5]},
    )
    check(
        "2 the team lists the MCP link a pinned key names",
        made_link.status_code == 201 and bool(links_before),
        {"made": made_link.status_code, "listed": links_before[:5]},
    )

    # 3. The recording itself, on the stack above. Each service's port goes in the child's environment under the name
    # the probe reads; OPS_USECASE_DB, which the probe checks to know the stack is this run's, is inherited.
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env |= {f"OPS_{name.upper()}_PORT": str(port) for name, port in ports.items()}
    env["OWNER_PASSWORD"] = OWNER_PASSWORD
    argv = [
        "uv",
        "run",
        "--quiet",
        "python",
        "scripts/key_reach_probe.py",
        "--origin",
        f"http://127.0.0.1:{CONSOLE_PORT}",
        "--owner",
        OWNER,
        "--team",
        TEAM,
        "--write",
    ]
    started = time.time()
    try:
        done = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)
        said = (done.stdout or "") + (done.stderr or "")
        exit_code = done.returncode
    except subprocess.TimeoutExpired:
        said, exit_code = f"no end after {PROBE_TIMEOUT_S} s", -1
    print(said[-4000:], flush=True)
    # A file a commit already holds does not count: it must be newer than this run's start.
    ran = exit_code == 0 and RECORDING.exists() and RECORDING.stat().st_mtime >= started - 1
    check(
        "3 the probe ran to its end and wrote the recording",
        ran,
        {"exit": exit_code, "last lines": said[-600:]},
    )

    table: dict[str, Any] = json.loads(RECORDING.read_text()) if ran else {}
    rows: list[dict[str, Any]] = table.get("rows", [])
    shown = dict(sorted(Counter(r["outcome"] for r in rows).items()))
    digest = hashlib.sha256(RECORDING.read_bytes()).hexdigest() if ran else "none"
    # The summary line three runs are compared by: the same commit gives the same digest.
    print(
        f"KEY-REACH shapes={len(table.get('shapes', []))} rows={len(rows)} {shown} "
        f"undecided by service {table.get('undecidedByService')} sha256={digest}",
        flush=True,
    )
    if ran:
        kept = evidence_dir("uc-1007", "key-reach.json")
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_bytes(RECORDING.read_bytes())

    # 4. A key of every shape the platform makes was made; the three it refuses are the platform's own rule and say so.
    not_made = {r["shape"]: r.get("code") for r in rows if r["outcome"] == "not_made"}
    check(
        "4 the shapes not made are the three the platform refuses, and no other",
        set(not_made) == REFUSED,
        {"not made": not_made, "shapes": table.get("shapes")},
    )
    check(
        "4 the platform names its refusal validation_failed",
        bool(not_made) and set(not_made.values()) == {"validation_failed"},
        not_made,
    )

    # 5. The key that may read and write, pinned to nothing, has an allow row in every service. Every service lists a
    # health route and the probe calls it too, so this shows the service answered at its port; it does not show that the
    # service checked the key.
    writer = [r for r in rows if r["shape"] == "read+write/any"]
    for name in SERVICES:
        allowed = [r for r in writer if r["service"] == name and r["outcome"] == "allow"]
        check(
            f"5 the read and write key is allowed somewhere in {name}",
            bool(allowed),
            {"rows": sum(1 for r in writer if r["service"] == name)},
        )

    # 6. Every service answered the recording with something other than a timeout.
    for name in SERVICES:
        mine = [r for r in rows if r["service"] == name]
        answered = [r for r in mine if not (r["outcome"] == "undecided" and r.get("code") == "timeout")]
        check(
            f"6 {name} answered the recording",
            bool(answered),
            {"rows": len(mine), "timeouts": len(mine) - len(answered)},
        )

    # 7. The recording's write calls reach the workflow and the link too, and a pinned shape made after they are gone
    # would name a record that does not exist. Both lists must still hold what they held before.
    after = bearer(signed_in(public, OWNER, OWNER_PASSWORD), TEAM)
    workflows_after, links_after = team_lists(after)
    lost = [i for i in workflows_before + links_before if i not in workflows_after + links_after]
    check("7 the recording left the workflow and the MCP link in the team", not lost, {"gone": lost})
finish()
