# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-963 a builder brings an agent in from a file or a blank start, sdk layer:
docs/usecases/agents-service/a-builder-brings-an-agent-in.md, steps 10 to 12.

platform-service sign-in and agents-service on its fixture tools. A builder checks a spec file naming a tool the team
lacks through the Python SDK, tries to apply it and is refused with the field's path, then applies a file holding only
a name and a role."""

from __future__ import annotations

import secrets

from apps_walk import AUTH, signed_sdk
from usecase_harness import agents, check, finish, platform

name = f"Clinic rebooking desk {secrets.token_hex(2)}"
broken = {"apiVersion": "ops.ai/v2", "name": name, "role": "Rebooks missed appointments.", "toolIds": ["no_such_tool"]}
blank = {"apiVersion": "ops.ai/v2", "name": f"Blank desk {secrets.token_hex(2)}", "role": "Answers clinic questions."}

with platform(), agents(env=AUTH):
    ops = signed_sdk("builder")
    from ops_ai import OpsError

    checked = ops.agents.validate_spec(broken)
    paths = [p.get("path") for p in checked.get("problems") or []]
    check("10 validate_spec fails a file naming a tool the team lacks, at its path", checked.get("ok") is False and "/toolIds/0" in paths, checked)

    try:
        ops.agents.apply_spec(broken)
        refused: Exception | None = None
    except OpsError as exc:
        refused = exc
    saved = [a for a in ops.agents.list(search=name) if a.get("name") == name]
    check("11 apply_spec of that file raises naming the path, and nothing is saved", refused is not None and "/toolIds/0" in str(refused) and saved == [], {"refused": repr(refused), "saved": saved})

    made = ops.agents.apply_spec(blank)
    back = ops.agents.spec(made["agentId"])
    spec = back.get("spec") or {}
    check("12 a name and a role are enough: apply_spec creates it and it reads back as typed", made.get("action") == "created" and spec.get("name") == blank["name"] and spec.get("role") == blank["role"], {"made": made, "back": str(back)[:300]})

finish()
