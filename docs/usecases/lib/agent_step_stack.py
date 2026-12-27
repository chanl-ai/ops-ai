"""The stack the agent-step use cases share (uc-966): platform-service signing the seeded people in with write approvals
on and the two-person rule on, the fake bank on https, tools-service as the gateway, models-service on the fake OpenAI
(one rule: a message that says "Freeze the disputed account" and names a CHQ number calls the bank write), agents-service and a workflow worker. The agents_v2 flag is on, as
a team that runs an agent's own loop in a workflow has it. No real model is called.

`agent_step_stack` yields the services and the published fixture: a tool module with one bank write that needs one
approver, and an agent that holds the write, published."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace

from apps_walk import AUTH
from fake_bank_https import HOST, fake_bank
from main_chains import ACCOUNT, publish_bank_module
from usecase_harness import (
    AGENTS_PORT,
    TOOLS_PORT,
    agents,
    as_role,
    bearer,
    check,
    data,
    engine_worker,
    fake_openai,
    models,
    new_agent,
    platform,
    save_agent,
    signed_in,
    tools,
)

WRITE_AT_BANK = f"/v1/accounts/{ACCOUNT}/holds"


def holds(bank: SimpleNamespace) -> list[dict[str, str]]:
    return [r for r in bank.received if r["method"] == "POST" and r["path"] == WRITE_AT_BANK]


@contextmanager
def agent_step_stack(name: str) -> Generator[SimpleNamespace]:
    """`bank`, `gw` (tools), `api` (agents), `accounts` (platform), `who` (headers per seeded role), `write` (the tool's
    name) and `agent` (the published agent's id)."""
    os.environ["OPS_FLAGS"] = json.dumps(["agents_v2"])
    run = int(time.time())
    with ExitStack() as stack:
        rules = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="agent-step-rules-")))
        # The write's name carries the run, so the one rule is written once it is known.
        rule = {"when": "Freeze the disputed account.*?(?P<account>CHQ-\\d+)", "tool": f"freeze_account_{run}", "arguments": {"accountId": "{account}"}}
        (rules / "script.json").write_text(json.dumps({"rules": [rule]}))
        bank = stack.enter_context(fake_bank())
        accounts, _inner = stack.enter_context(platform())
        fake = stack.enter_context(fake_openai(rules))
        models_url = stack.enter_context(models({"OPS_MODELS_FAKE_OPENAI_URL": fake}))
        # The write's approval switch and the two-person rule are the admin's policies; each person signs in after them.
        admin = bearer(signed_in(accounts, "w.kamau@harborpine.example"), "team_ops")
        # Only an Admin approves their own request, so the builder and approver below never decide their own.
        put = accounts.put("/v1/policies/toolWritesNeedApproval", json={"value": True}, headers=admin)
        check("setup: the admin sets toolWritesNeedApproval", put.status_code == 200, put.text[:200])
        who = {role: as_role(accounts, role) for role in ("builder", "approver", "security")}
        gateway = f"http://127.0.0.1:{TOOLS_PORT}"
        gw = stack.enter_context(
            tools(settings={**bank.settings, **AUTH, "OPS_AGENTS_URL": f"http://127.0.0.1:{AGENTS_PORT}"})
        )
        api = stack.enter_context(
            agents(gateway_url=gateway, models_url=models_url, models_key="mk_dev_agents", env=AUTH)
        )
        stack.enter_context(
            engine_worker(
                name,
                {"OPS_GATEWAY_URL": gateway, "OPS_MODELS_URL": models_url, "OPS_MODELS_KEY": "mk_dev_agents", **AUTH},
            )
        )
        for path, value in (("hosts", HOST), ("ranges", bank.range)):
            gw.post(f"/v1/egress/{path}", json={"value": value, "note": "agent step use case"}, headers=who["security"])
        _module, _read, write = publish_bank_module(
            gw, run, approval=True, team=who["builder"], security=who["security"]
        )
        time.sleep(31)  # agents-service keeps each tenant's tool list for 30 seconds
        made = data(
            api.post("/v1/agents", json=new_agent("Account desk", "Freezes accounts"), headers=who["builder"])
        )
        granted = data(save_agent(api, made["id"], {"toolIds": [write]}, headers=who["builder"]))
        live = api.post(
            f"/v1/agents/{made['id']}/publish-requests",
            json={"version": granted["version"], "note": "agent step"},
            headers=who["builder"],
        )
        check("setup: the agent that holds the write is live", data(live).get("status") == "approved", live.text[:200])
        yield SimpleNamespace(bank=bank, gw=gw, api=api, accounts=accounts, who=who, write=write, agent=str(made["id"]))
