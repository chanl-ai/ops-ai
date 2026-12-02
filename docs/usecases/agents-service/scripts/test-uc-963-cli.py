# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-963 a builder brings an agent in from a file or a blank start, cli layer:
docs/usecases/agents-service/a-builder-brings-an-agent-in.md, steps 13 to 14.

platform-service sign-in and agents-service on its fixture tools. A builder runs `opsai agents validate` and `apply` on
a file naming a tool the team lacks, then `apply` on a file holding only a name and a role."""

from __future__ import annotations

import secrets
import tempfile
from pathlib import Path

import yaml
from apps_walk import AUTH, ops_cli
from usecase_harness import agents, check, finish, platform

folder = Path(tempfile.mkdtemp(prefix="uc-963-cli-"))
name = f"Clinic rebooking desk {secrets.token_hex(2)}"
broken, blank = folder / "broken.yaml", folder / "blank.yaml"
broken.write_text(yaml.safe_dump({"apiVersion": "ops.ai/v2", "name": name, "role": "Rebooks missed appointments.", "toolIds": ["no_such_tool"]}))
blank_name = f"Blank desk {secrets.token_hex(2)}"
blank.write_text(yaml.safe_dump({"apiVersion": "ops.ai/v2", "name": blank_name, "role": "Answers clinic questions."}))

with platform(), agents(env=AUTH):
    checked_code, checked = ops_cli("builder", "agents", "validate", "-f", str(broken))
    applied_code, applied = ops_cli("builder", "agents", "apply", "-f", str(broken))
    _, listed = ops_cli("builder", "agents", "list", "--search", name)
    check(
        "13 validate exits 1 at /toolIds/0, and apply of that file exits 2 and makes nothing",
        checked_code == 1 and "/toolIds/0" in [p.get("path") for p in (checked or {}).get("problems", [])] and applied_code == 2 and listed == [],
        {"validate": (checked_code, checked), "apply": (applied_code, applied), "listed": listed},
    )
    code, made = ops_cli("builder", "agents", "apply", "-f", str(blank))
    aid = str((made or {}).get("agentId"))
    code_export, exported = ops_cli("builder", "agents", "export", aid)
    check(
        "14 apply of a name and a role creates the agent, and export reads them back",
        code == 0 and (made or {}).get("action") == "created" and code_export == 0 and (exported or {}).get("name") == blank_name and (exported or {}).get("role") == "Answers clinic questions.",
        {"made": (code, made), "exported": (code_export, exported)},
    )

finish()
