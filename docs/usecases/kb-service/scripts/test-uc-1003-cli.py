# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1003, cli layer: docs/usecases/kb-service/the-demo-knowledge-seed-wires-the.md. The command a person runs,
seed_demo_knowledge.py --agents, on the banker demo's stack as usecase_harness.demo() builds it but without the step
that imports the core bank module: a fresh stack. The seed must bring the bank module up itself and save ag_advisor
holding search_customers; agents-service refuses that save with 422 "search_customers is not a tool this team may use"
while no module serves the tool. The script owns its stack because the shared one already has the module. No model
call: the fake OpenAI only lets models-service start as the demo does."""

from __future__ import annotations

import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import httpx
from usecase_harness import (
    AGENTS_PORT,
    DEMO_JAMES,
    DEMO_RULES,
    TOOLS_PORT,
    agents,
    check,
    core_bank,
    data,
    dev_user,
    fake_openai,
    finish,
    kb,
    models,
    seed_demo_knowledge,
    seed_fixture_knowledge,
    tools,
)

WANTED = "search_customers"
# Who wires the demo agents: the builder who owns them, acting in the operations team (the seed's own default).
BUILDER = dev_user(DEMO_JAMES, team="team_ops")


def advisor_tools(api: httpx.Client) -> list[str]:
    """The tools ag_advisor's saved spec holds."""
    spec: dict[str, Any] = (data(api.get("/v1/agents/ag_advisor/spec", headers=BUILDER)) or {}).get("spec") or {}
    return [str(t) for t in spec.get("toolIds") or []]


def bank_modules(gw: httpx.Client, host: str) -> list[dict[str, Any]]:
    """Each module calling `host`, with the versions it has published or has waiting."""
    listed: list[dict[str, Any]] = data(gw.get("/v1/tool-modules", params={"pageSize": 50})).get("data") or []
    return [
        data(gw.get(f"/v1/tool-modules/{m['id']}")) for m in listed if host in str(m.get("endpoint") or "")
    ]


with ExitStack() as stack:
    fake = stack.enter_context(fake_openai(DEMO_RULES))
    models_url = stack.enter_context(models({"OPS_MODELS_FAKE_OPENAI_URL": fake}))
    bank = stack.enter_context(core_bank())
    agents_url = f"http://127.0.0.1:{AGENTS_PORT}"
    gw = stack.enter_context(tools({**bank["settings"], "OPS_AGENTS_URL": agents_url}, approval_rules=True))
    files = stack.enter_context(tempfile.TemporaryDirectory(prefix="usecase-kb-"))
    kb_client = stack.enter_context(kb(Path(files)))
    kb_url = str(kb_client.base_url).rstrip("/")
    seed_fixture_knowledge(kb_url, kb_client.files_url)
    api = stack.enter_context(
        agents(
            gateway_url=f"http://127.0.0.1:{TOOLS_PORT}",
            models_url=models_url,
            models_key="mk_dev_agents",
            kb_url=kb_url,
            env={"OPS_AGENTS_SEED_FILE": "seed/chat_agents.json"},
        )
    )
    # What the demo stack lets tools-service reach; the bank module itself and its BANK_API_KEY are left to the seed.
    gw.post("/v1/egress/hosts", json={"value": bank["host"], "note": "fresh stack"})
    gw.post("/v1/egress/ranges", json={"value": bank["range"], "note": "fresh stack"})

    before = advisor_tools(api)
    check(
        "1 a fresh stack has no bank module and the advisor holds no search_customers",
        not bank_modules(gw, bank["host"]) and WANTED not in before,
        {"modules": [m.get("name") for m in bank_modules(gw, bank["host"])], "advisor": before},
    )

    stopped = ""
    try:
        seed_demo_knowledge(kb_url, kb_client.files_url, agents_url=agents_url)
    except SystemExit as exc:
        stopped = str(exc.code)
    check("2 the seed with --agents ends without an error", not stopped, stopped)
    held = advisor_tools(api)
    check(f"3 ag_advisor is saved holding {WANTED}", WANTED in held, {"toolIds": held, "seed said": stopped[-400:]})

    # The second run finds the module up to date: the review it opened the first time is not repeated.
    versions = [len(m.get("versions") or []) for m in bank_modules(gw, bank["host"])]
    stopped = ""
    try:
        seed_demo_knowledge(kb_url, kb_client.files_url, agents_url=agents_url)
    except SystemExit as exc:
        stopped = str(exc.code)
    again = [len(m.get("versions") or []) for m in bank_modules(gw, bank["host"])]
    check(
        "4 a second run adds no module version",
        bool(versions) and again == versions,
        {"versions before": versions, "after": again, "seed said": stopped[-400:]},
    )

finish()
