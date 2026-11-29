# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-952 Every account chats on the install's shared default model, sdk layer:
docs/usecases/models-service/every-account-chats-on-the-install.md, steps 8.

The install of the api layer (platform-service in multi mode, `local` its own account, `birch` one more, the fake model as
the install's model). The Python SDK (`ops.models.aliases()`, `ops.models.shared_default()`), the command line
(`opsai models aliases`, `opsai models shared`) and the TypeScript SDK's generated types all carry the shared flag, and
the shared default's endpoint reaches only the install account's Owner."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from ops_ai import OpsAI
from shared_default import AUTH, MODE, admin_of, holder, make_account, models_with
from usecase_harness import AGENTS_PORT, MODELS_PORT, PLATFORM_PORT, ROOT, agents, check, fake_openai, finish, platform

HOLDER_TEAM = "team_platform"
ADMIN_TEAM = "team_birch_sec"
SERVICES = {
    "platform": f"http://127.0.0.1:{PLATFORM_PORT}",
    "agents": f"http://127.0.0.1:{AGENTS_PORT}",
    "models": f"http://127.0.0.1:{MODELS_PORT}",
}


def token_of(headers: dict[str, str]) -> str:
    return headers["Authorization"].removeprefix("Bearer ")


def command(token: str, team: str, *argv: str) -> Any:
    """`opsai models <argv> --json` as the person holding `token`, its output read back."""
    folder = Path(tempfile.mkdtemp(prefix="uc952-cli-"))
    path = folder / "config.json"
    profile = {"baseUrl": SERVICES["platform"], "accessToken": token, "team": team, "services": SERVICES}
    path.write_text(json.dumps({"current": "local", "profiles": {"local": profile}}))
    done = subprocess.run(
        [sys.executable, "-m", "ops_ai.cli", "models", *argv, "--json"],
        cwd=ROOT,
        env={**os.environ, "OPS_CONFIG": str(path)},
        text=True,
        capture_output=True,
        timeout=120,
        check=False,
    )
    try:
        return json.loads(done.stdout) if done.returncode == 0 else {"exit": done.returncode, "said": done.stderr[-300:]}
    except ValueError:
        return {"exit": done.returncode, "said": (done.stdout + done.stderr)[-300:]}


with ExitStack() as stack:
    shared_v1 = stack.enter_context(fake_openai(Path(tempfile.mkdtemp(prefix="uc952-sdk-fake-"))))
    public, _inner = stack.enter_context(platform(env=MODE))
    made = make_account("birch", "acct_birch")
    check("0 account birch is written", made.returncode == 0, (made.stdout + made.stderr)[-300:])
    base = stack.enter_context(models_with(shared_v1, agents_port=AGENTS_PORT))
    stack.enter_context(agents(models_url=base, models_key="mk_dev_agents", model_alias="default", env=AUTH))
    admin, owner = token_of(admin_of(public, "birch")), token_of(holder(public))

    as_admin = OpsAI(base_url=SERVICES["platform"], access_token=admin, team=ADMIN_TEAM, services=SERVICES)
    as_owner = OpsAI(base_url=SERVICES["platform"], access_token=owner, team=HOLDER_TEAM, services=SERVICES)
    try:
        listed = as_admin.models.aliases()
        card = as_admin.models.shared_default()
        full = as_owner.models.shared_default()
    except Exception as exc:  # the call the SDK does not have yet, or the route that does not answer
        listed, card, full = [], {}, {}
        said = f"{type(exc).__name__}: {exc}"
    else:
        said = ""
    check(
        "8 the Python SDK lists the shared alias with its flag and reads the shared default, the endpoint only for "
        "the install account's Owner",
        any(a.get("name") == "default" and a.get("shared") is True for a in listed)
        and card.get("status") == "in_use"
        and "baseUrl" not in card
        and "keyRef" not in card
        and shared_v1.removesuffix("/v1") in str(full.get("baseUrl")),
        {"aliases": listed[:2], "card": card, "owner": full, "said": said},
    )

    cli_aliases = command(admin, ADMIN_TEAM, "aliases")
    cli_card = command(admin, ADMIN_TEAM, "shared")
    cli_full = command(owner, HOLDER_TEAM, "shared")
    check(
        "8a the command line shows the same: the flag on the aliases, the redacted read for an admin, the endpoint for the Owner",
        isinstance(cli_aliases, list)
        and any(a.get("name") == "default" and a.get("shared") is True for a in cli_aliases)
        and cli_card.get("status") == "in_use"
        and "baseUrl" not in cli_card
        and shared_v1.removesuffix("/v1") in str(cli_full.get("baseUrl")),
        {"aliases": cli_aliases, "card": cli_card, "owner": cli_full},
    )

generated = {
    "typescript": (ROOT / "sdk/typescript/src/generated/agents.ts", "        ModelAlias: {", "\n        };"),
    "python": (ROOT / "sdk/python/src/ops_ai/_generated/agents/models.py", "class ModelAlias(TypedDict, closed=True):", "\nclass "),
}
carries = {
    name: "shared" in path.read_text().split(start, 1)[-1].split(end, 1)[0]
    for name, (path, start, end) in generated.items()
}
check(
    "8b both SDKs' generated layers carry the shared flag on a model alias",
    carries.get("typescript") is True and carries.get("python") is True,
    carries,
)

finish()
