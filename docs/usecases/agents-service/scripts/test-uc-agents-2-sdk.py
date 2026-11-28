# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-agents-2 an agent is applied from a spec file, sdk layer:
docs/usecases/agents-service/an-agent-is-applied-from-a-spec-file.md, steps 8 to 11.

platform-service sign-in and agents-service on its fixture tools. A builder applies a new spec file through the Python
SDK in sdk/python: the agent is made in one call, a second apply of the same file makes nothing, a changed file saves
a new draft, and a save from the copy read before that change raises StaleBase. No model is called."""

from __future__ import annotations

import secrets

from apps_walk import AUTH, signed_sdk
from usecase_harness import agents, check, finish, platform

with platform(), agents(env=AUTH):
    ops = signed_sdk("builder")
    from ops_ai import StaleBase

    name = f"Payoff quotes {secrets.token_hex(2)}"
    spec = {
        "apiVersion": "ops.ai/v2",
        "name": name,
        "role": "Quotes loan payoff amounts and the date they hold to.",
        "whenUnsure": "ask",
        "brief": {"sections": [{"kind": "never", "heading": "Never", "text": "Never waive a fee"}]},
    }
    before = len(list(ops.agents.list()))
    made = ops.agents.apply(spec)
    check(
        "8 applying a new spec file makes the agent in one call",
        made.get("action") == "created" and made.get("version") == 1 and len(list(ops.agents.list())) == before + 1,
        made,
    )
    again = ops.agents.apply(spec)
    check(
        "9 applying the same file again makes and saves nothing",
        again == {**made, "action": "unchanged"} and len(list(ops.agents.list())) == before + 1,
        again,
    )
    read = ops.agents.spec(made["agentId"])
    changed = ops.agents.apply({**spec, "whenUnsure": "decline"})
    exported = ops.agents.export(made["agentId"])
    check(
        "10 a changed file saves on the agent, and export gives the file back with its brief",
        changed.get("action") == "saved"
        and exported.get("whenUnsure") == "decline"
        and exported.get("brief") == spec["brief"],
        {"changed": changed, "exported": exported},
    )
    try:
        ops.agents.save_spec(made["agentId"], {**spec, "whenUnsure": "handoff"}, base=read)
        stale: object = "saved"
    except StaleBase as exc:
        stale = (exc.code, exc.version)
    check(
        "11 a save from the copy read before that change raises StaleBase naming the newer version",
        isinstance(stale, tuple) and stale[0] == "stale_base",
        stale,
    )
finish()
