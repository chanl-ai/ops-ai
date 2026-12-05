# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-agents-2 an agent is applied from a spec file, cli layer:
docs/usecases/agents-service/an-agent-is-applied-from-a-spec-file.md, steps 12 to 17 and 28.

platform-service sign-in and agents-service on its fixture tools. A builder keeps an agent as a YAML file and runs
`opsai agents` signed in as their dev role: apply makes the agent, a second apply changes nothing, export writes the
file back, validate exits 1 on a file that breaks a rule, and apply of that file exits 2 and saves nothing. Then the
file's own eval case gates publish: eval exits 1 naming it, publish exits 3 with eval_failed, and with the case fixed
publish goes through (this team's policy publishes without review). Turns run on the scripted model, which answers "I could not find that"."""

from __future__ import annotations

import secrets
import tempfile
from pathlib import Path

import yaml
from apps_walk import AUTH, ops_cli
from usecase_harness import agents, check, finish, platform

folder = Path(tempfile.mkdtemp(prefix="uc-agents-2-cli-"))
name = f"Desk triage {secrets.token_hex(2)}"
spec = {
    "apiVersion": "ops.ai/v2",
    "name": name,
    "role": "Sorts IT desk tickets by urgency and asks for the device name.",
    "whenUnsure": "handoff",
}
case = {"name": "asks for the device", "say": "My laptop will not start.", "expect": {"contains": ["device name"]}}
gated = {**spec, "name": f"{name} gated", "evals": {"cases": [case]}}
fixed = {**gated, "evals": {"cases": [{**case, "expect": {"contains": ["could not find"]}}]}}
good, bad = folder / "agent.yaml", folder / "broken.yaml"
(folder / "gated.yaml").write_text(yaml.safe_dump(gated))
(folder / "fixed.yaml").write_text(yaml.safe_dump(fixed))
good.write_text(yaml.safe_dump(spec))
bad.write_text(yaml.safe_dump({**spec, "name": f"{name} 2", "loop": {"kind": "auto", "maxStepz": 3}}))

with platform(), agents(env=AUTH):
    code, made = ops_cli("builder", "agents", "apply", "-f", str(good))
    check(
        "12 `opsai agents apply -f` makes the agent from the file",
        code == 0 and isinstance(made, dict) and made.get("action") == "created",
        (code, made),
    )
    code, again = ops_cli("builder", "agents", "apply", "-f", str(good))
    check("13 a second apply of the same file changes nothing", code == 0 and again.get("action") == "unchanged", again)
    aid = made.get("agentId") if isinstance(made, dict) else ""
    code, exported = ops_cli("builder", "agents", "export", str(aid))
    check(
        "14 `opsai agents export` gives the file back",
        code == 0 and isinstance(exported, dict) and {k: exported.get(k) for k in spec} == spec,
        (code, exported),
    )
    checked_code, checked = ops_cli("builder", "agents", "validate", "-f", str(bad))
    applied_code, applied = ops_cli("builder", "agents", "apply", "-f", str(bad))
    _, listed = ops_cli("builder", "agents", "list", "--search", f"{name} 2")
    check(
        "15 validate exits 1 naming the field, and apply of that file exits 2 and makes nothing",
        checked_code == 1
        and [p["path"] for p in checked.get("problems", [])] == ["/loop/maxStepz"]
        and applied_code == 2
        and listed == [],
        {"validate": (checked_code, checked), "apply": (applied_code, applied), "listed": listed},
    )
    _, made = ops_cli("builder", "agents", "apply", "-f", str(folder / "gated.yaml"))
    gid = str(made.get("agentId") if isinstance(made, dict) else "")
    ran_code, ran = ops_cli("builder", "agents", "eval", gid)
    results = ran.get("results", []) if isinstance(ran, dict) else []
    pub_code, pub = ops_cli("builder", "agents", "publish", gid)
    check(
        "16 eval runs the file's case and exits 1 naming it; publish exits 3 with eval_failed",
        ran_code == 1
        and [(r["caseName"], r["draft"]["status"]) for r in results] == [("asks for the device", "fail")]
        and pub_code == 3
        and "eval_failed" in str(pub),
        {"eval": (ran_code, ran), "publish": (pub_code, pub)},
    )
    ops_cli("builder", "agents", "apply", "-f", str(folder / "fixed.yaml"))
    pub_code, req = ops_cli("builder", "agents", "publish", gid)
    check(
        "17 with the case fixed, publish runs it and the request passes the gate",
        pub_code == 0 and isinstance(req, dict) and req.get("status") == "approved" and str(req.get("id", "")),
        (pub_code, req),
    )
    # 28 update changes one field: the instructions are saved on the spec (PATCH refuses them with use_spec), a rename
    # alone is a PATCH, and the rest of the file stands.
    said = "Ask for the device name before anything else."
    up_code, up = ops_cli("builder", "agents", "update", str(aid), "--instructions", said)
    ren_code, _ = ops_cli("builder", "agents", "update", str(aid), "--name", f"{name} renamed")
    _, after = ops_cli("builder", "agents", "export", str(aid))
    check(
        "28 `opsai agents update` saves the instructions on the spec, renames by itself, and keeps the rest",
        up_code == 0
        and ren_code == 0
        and isinstance(after, dict)
        and after.get("instructions") == said
        and after.get("name") == f"{name} renamed"
        and after.get("role") == spec["role"]
        and after.get("whenUnsure") == "handoff",
        {"update": (up_code, up), "rename": ren_code, "after": after},
    )
finish()
