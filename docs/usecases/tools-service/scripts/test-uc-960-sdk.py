# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-960, sdk layer: docs/usecases/tools-service/a-developer-uploads-a-python-function.md, steps 1 to 7.

platform-service sign-in, agents-service for the Security review, tools-service, and runner-service running the
function. A builder writes a ten-line loan scoring function with named parameters, uploads it with
`ops.tools.publish`, and Security approves it; a Real run of the tool answers from the sandbox. A second upload
changes the same module, an import the sandbox lacks is refused with its name, and a secret is refused before any
request. No model is called."""

from __future__ import annotations

import importlib.util
import secrets
import sys
import tempfile
from pathlib import Path

from apps_walk import AUTH, signed_sdk
import httpx
from usecase_harness import TOOLS_PORT, agents, check, data, finish, platform, runner, service_headers, tools

TAG = secrets.token_hex(2)
SCORING = f'''
import math

from ops_ai import tool


@tool
def score_{TAG}(amount: float, months: int, grace: bool = False) -> dict:
    """Scores a loan file by its monthly payment."""
    payment = math.ceil(amount / months)
    return {{"payment": payment, "affordable": payment < 500 or grace}}


@tool
def fetches_{TAG}(url: str) -> int:
    import requests

    return requests.get(url).status_code
'''


# The same function changed, as the developer's next commit holds it.
CHANGED = f'''
from ops_ai import tool


@tool
def score_{TAG}(amount: float, months: int, grace: bool = False) -> dict:
    """Scores a loan file by its monthly payment, rounded to the dollar."""
    return {{"payment": round(amount / months), "affordable": True}}
'''


def loaded(text: str, name: str) -> object:
    folder = Path(tempfile.mkdtemp(prefix="uc-960-"))
    (folder / f"{name}.py").write_text(text)
    spec = importlib.util.spec_from_file_location(name, folder / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


with (
    platform(),
    agents(gateway_url=f"http://127.0.0.1:{TOOLS_PORT}", env=AUTH),
    runner() as runner_url,
    tools(settings={**AUTH, "OPS_RUNNER_URL": runner_url}),
):
    ops = signed_sdk("builder")
    security = signed_sdk("security")
    from ops_ai import OpsError, ToolRefused

    scoring = loaded(SCORING, "scoring")
    score = getattr(scoring, f"score_{TAG}")
    name = f"score-{TAG}"

    first = ops.tools.publish(score, name=name, note="First upload")
    check(
        "1 the first upload makes a code module whose version waits for or passes review",
        first.get("status") in ("in_review", "published") and str(first.get("moduleId", "")).strip() != "",
        first,
    )
    if first.get("status") == "in_review":
        review = ops.tools.review_of(ops.tools.get(first["moduleId"]))
        security.tools.decide_review(review, "approved")
    module = ops.tools.get(first["moduleId"])
    check("2 once Security approves, the module is published", module.get("status") == "published", module)

    # The call an agent's turn makes to the gateway.
    call = {"tool": f"score_{TAG}", "input": {"amount": 12000, "months": 24}, "key": f"uc960-{TAG}",
            "runContext": {"act": "agent:uc-960"}}  # fmt: skip
    with httpx.Client(base_url=f"http://127.0.0.1:{TOOLS_PORT}", timeout=60) as gw:
        me = ops.raw.platform.me_get()
        tenant = str(me.get("tenantId") or (me.get("principal") or {}).get("tenantId") or "")
        headers = service_headers("tools", tenant=tenant, service="agents", team="team_ops") | {"X-Team-Id": "team_ops"}
        ran = data(gw.post("/v1/calls", json=call, headers=headers))
    check(
        "3 an agent's call runs the function with named parameters in the sandbox",
        (ran or {}).get("output") == {"payment": 500, "affordable": False},
        ran,
    )

    # The tool page's Real run: the same gateway call, made as the module's owner, runs the function too.
    real = ops.tools.run_module(first["moduleId"], f"score_{TAG}", {"amount": 12000, "months": 24}, real=True)
    check(
        "7 the tool page's Real run runs the function rather than answering from the mock",
        real.get("output") == {"payment": 500, "affordable": False} and not real.get("mocked"),
        real,
    )

    changed = getattr(loaded(CHANGED, "scoring_changed"), f"score_{TAG}")
    again = ops.tools.publish(changed, name=name, note="Rounded payment")
    same = [m for m in ops.tools.list(search=name) if m.get("name") == name]
    check(
        "4 a second upload of the same name gives the same module a new version",
        again.get("moduleId") == first["moduleId"] and again.get("version") != first.get("version") and len(same) == 1,
        {"again": again, "modules": [m.get("id") for m in same]},
    )

    try:
        ops.tools.publish(getattr(scoring, f"fetches_{TAG}"), name=f"fetch-{TAG}")
        refused: object = "uploaded"
    except OpsError as exc:
        refused = (exc.status, exc.code, (exc.details or {}).get("module"))
    check(
        "5 a function that imports a package the sandbox lacks is refused, naming it",
        refused == (422, "import_not_available", "requests"),
        refused,
    )

    before = len(list(ops.tools.list(search=TAG)))
    try:
        ops.tools.publish(score, name=f"secret-{TAG}", secrets=["BANK_KEY"])
        secret: object = "uploaded"
    except ToolRefused as exc:
        secret = str(exc)
    check(
        "6 asking to send a secret is refused before any request",
        "secrets" in str(secret) and len(list(ops.tools.list(search=TAG))) == before,
        secret,
    )
finish()
