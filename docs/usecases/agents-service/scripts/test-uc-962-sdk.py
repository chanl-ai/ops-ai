# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-962 a builder describes an agent and gets a draft, sdk layer:
docs/usecases/agents-service/a-builder-describes-an-agent-and.md, steps 7 to 10.

platform-service sign-in, and agents-service with its turns through models-service on the scripted provider. A builder
drafts through the Python SDK, skips the tests part and revises, tries the draft and creates the agent from it; a
viewer is refused. The description carries the drafter's answer (`answer {...}`), as the api layer's does."""

from __future__ import annotations

import json
import secrets

from apps_walk import AUTH, signed_sdk
from usecase_harness import agents, check, finish, models, platform

name = f"Payoff quotes {secrets.token_hex(2)}"
answer = {
    "reply": "Drafted a payoff desk.",
    "spec": {
        "apiVersion": "ops.ai/v2",
        "name": name,
        "role": "Quotes loan payoff amounts and the date they hold to.",
        "instructions": "Ask for the loan number first.",
        "evals": {"cases": [{"name": "a payoff", "say": "Payoff for 4411?", "expect": {"mode": ["direct"]}}]},
    },
}
description = f"Quote loan payoffs. answer {json.dumps(answer)}"
env = {**AUTH, "OPS_AGENTS_BUILDER_ALIAS": "bank-standard"}

with (
    platform(),
    models() as models_url,
    agents(env=env, models_url=models_url, models_key="mk_dev_agents", model_alias="bank-standard"),
):
    ops = signed_sdk("builder")
    from ops_ai import Forbidden

    drafted = ops.agents.draft(description)
    check("7 the SDK drafts a spec from a description", drafted["spec"].get("name") == name, drafted.get("reply"))

    revised = ops.agents.draft(description, draft=drafted["spec"], skipped=["tests"], message="No tests yet")
    tests = next(s for s in revised["sections"] if s["name"] == "tests")
    check(
        "8 a skipped part comes back empty",
        "evals" not in revised["spec"] and tests["status"] == "empty",
        {"spec": revised["spec"], "tests": tests},
    )

    turn = ops.agents.try_spec(revised["spec"], "What is the payoff on loan 4411?")
    made = ops.agents.apply_spec(revised["spec"])
    check(
        "9 the draft tries with a reply and no thread, then one call creates it",
        bool(turn.get("reply")) and "threadId" not in turn and made.get("action") == "created",
        {"turn": turn, "made": made},
    )

    try:
        signed_sdk("viewer").agents.draft("Quote loan payoffs.")
        refused = None
    except Forbidden as exc:
        refused = exc
    check("10 a viewer without agents create is refused", refused is not None, repr(refused))

finish()
