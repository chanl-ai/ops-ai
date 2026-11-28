# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-agents-2 an agent is applied from a spec file, cli layer:
docs/usecases/agents-service/an-agent-is-applied-from-a-spec-file.md, steps 12 to 15.

platform-service sign-in and agents-service on its fixture tools. A builder keeps an agent as a YAML file and runs
`opsai agents` signed in as their dev role: apply makes the agent, a second apply changes nothing, export writes the
file back, validate exits 1 on a file that breaks a rule, and apply of that file exits 2 and saves nothing. No model
is called."""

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
good, bad = folder / "agent.yaml", folder / "broken.yaml"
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
finish()
