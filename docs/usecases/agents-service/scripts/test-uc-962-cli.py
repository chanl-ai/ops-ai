# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-962 a builder describes an agent and gets a draft, cli layer:
docs/usecases/agents-service/a-builder-describes-an-agent-and.md, steps 11 to 13.

platform-service sign-in, and agents-service with its turns through models-service on the scripted provider. A builder
runs `opsai agents draft` to write a spec file, `opsai agents try` on it, and `opsai agents apply` to create the agent;
`opsai agents export` then prints the same file."""

from __future__ import annotations

import json
import secrets
import tempfile
from pathlib import Path

import yaml
from apps_walk import AUTH, ops_cli
from usecase_harness import agents, check, finish, models, platform

folder = Path(tempfile.mkdtemp(prefix="uc-962-cli-"))
name = f"Desk triage {secrets.token_hex(2)}"
answer = {
    "reply": "Drafted a desk triage agent.",
    "spec": {
        "apiVersion": "ops.ai/v2",
        "name": name,
        "role": "Sorts IT desk tickets by urgency and asks for the device name.",
        "whenUnsure": "handoff",
    },
}
out = folder / "agent.yaml"
env = {**AUTH, "OPS_AGENTS_BUILDER_ALIAS": "bank-standard"}

with (
    platform(),
    models() as models_url,
    agents(env=env, models_url=models_url, models_key="mk_dev_agents", model_alias="bank-standard"),
):
    description = f"Sort IT desk tickets. answer {json.dumps(answer)}"
    code, drafted = ops_cli("builder", "agents", "draft", description, "-o", str(out))
    written = yaml.safe_load(out.read_text()) if out.exists() else {}
    check("11 `opsai agents draft -o` writes the drafted spec file", code == 0 and written.get("name") == name, drafted)

    code, turn = ops_cli("builder", "agents", "try", "-f", str(out), "--say", "My laptop will not start.")
    check("12 `opsai agents try` runs one turn of the file", code == 0 and bool((turn or {}).get("reply")), turn)

    code, made = ops_cli("builder", "agents", "apply", "-f", str(out))
    agent = str((made or {}).get("agentId"))
    code_export, exported = ops_cli("builder", "agents", "export", agent, "--format", "json")
    # Export adds the agent's id and who answers for it, to read; the rest is the drafted file.
    document = {k: v for k, v in (exported or {}).items() if k not in ("id", "governance")}
    check(
        "13 apply creates the agent and export prints the drafted file back",
        code == 0 and code_export == 0 and document == written,
        {"made": made, "exported": exported, "written": written},
    )

finish()
