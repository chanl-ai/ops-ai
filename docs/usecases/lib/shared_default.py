"""Shared setup for the shared default model use cases (uc-952, uc-953): one install with several accounts.

platform-service runs in multi mode with `local` as its bootstrap account (its Owner, Wanjiru Kamau, holds the install
right). Further accounts are written by platform-service's own seed command, one tenant per seed file, each with a
Security team, an account admin, a builder and an Owner: the nearest thing to a provisioner-made account the harness
can start. models-service runs on platform sign-in with the fake model as the install's model (OPENAI_API_BASE,
OPS_PROVIDER_MODEL_ID, OPS_PRICES) and public sign-up off, so the shared default is offered.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
from usecase_harness import PLATFORM_INTERNAL_PORT, PLATFORM_PORT, ROOT, _env, bearer, check, models, pg_url, signed_in

INSTALL_ACCOUNT = "local"
HOLDER = "w.kamau@harborpine.example"
HOLDER_TEAM = "team_platform"
MODEL_ID = "fake-chat"
# Dollars per million tokens: a fake answer of a few tokens costs cents, so a per-account budget of 10 runs out.
PRICE = {"input": "20000", "output": "20000"}
# The platform sign-in every service of the run uses, as lib/several_accounts.py sets it.
AUTH = {
    "OPS_AUTH_MODE": "platform",
    "OPS_PLATFORM_URL": f"http://127.0.0.1:{PLATFORM_PORT}",
    "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
}
MODE = {"OPS_TENANCY_MODE": "multi", "OPS_BOOTSTRAP_TENANT_ID": INSTALL_ACCOUNT}
# agents-service's, files-service's and the install's model keys, seeded in dev.
AGENTS_KEY = "mk_dev_agents"
EXTRACT_KEY = "mk_dev_extract"


def account_seed(slug: str, tenant: str) -> dict[str, Any]:
    """One account's seed file: a Security team with its admin, an Operations team with a builder, and an Owner."""
    security, ops = f"team_{slug}_sec", f"team_{slug}_ops"
    return {
        "tenant": {"id": tenant, "name": f"{slug.title()} Mutual", "allowedDomains": []},
        "owner": f"usr_{slug}_owner",
        "teams": [
            {"id": security, "name": "Security", "ownerGroups": ["security"], "scope": "all"},
            {"id": ops, "name": "Operations", "ownerGroups": ["operations"], "scope": "all"},
        ],
        "people": [
            {
                "id": f"usr_{slug}_owner",
                "name": f"{slug.title()} Owner",
                "email": f"{slug}.owner@harborpine.example",
                "teams": {security: "admin"},
                "everyTeam": ["admin", "security_admin"],
            },
            {
                "id": f"usr_{slug}_admin",
                "name": f"{slug.title()} Admin",
                "email": f"{slug}.admin@harborpine.example",
                "teams": {security: "admin"},
            },
            {
                "id": f"usr_{slug}_builder",
                "name": f"{slug.title()} Builder",
                "email": f"{slug}.builder@harborpine.example",
                "teams": {ops: "builder"},
            },
        ],
    }


def make_account(slug: str, tenant: str, *, tenancy: str = "multi") -> subprocess.CompletedProcess[str]:
    """Writes the account with `python -m ops_platform.seed`, on the run's database (platform-service has migrated it).
    Returns the process, so a refused tenant id can be read."""
    folder = Path(tempfile.mkdtemp(prefix=f"account-{slug}-"))
    seed_file = folder / "people.json"
    seed_file.write_text(json.dumps(account_seed(slug, tenant)))
    env = _env() | {
        "OPS_DATABASE_URL": pg_url(),
        "OPS_PLATFORM_SEED_FILE": str(seed_file),
        "OPS_SECURITY_TEAM_ID": f"team_{slug}_sec",
        "OPS_TENANCY_MODE": tenancy,
        "OPS_BOOTSTRAP_TENANT_ID": INSTALL_ACCOUNT,
    }
    return subprocess.run(
        ["uv", "run", "python", "-m", "ops_platform.seed"],
        cwd=ROOT / "services" / "platform-service",
        env=env,
        text=True,
        capture_output=True,
        timeout=120,
        check=False,
    )


def sign_in(public: httpx.Client, email: str, team: str) -> dict[str, str]:
    return bearer(signed_in(public, email), team)


def admin_of(public: httpx.Client, slug: str) -> dict[str, str]:
    return sign_in(public, f"{slug}.admin@harborpine.example", f"team_{slug}_sec")


def builder_of(public: httpx.Client, slug: str) -> dict[str, str]:
    return sign_in(public, f"{slug}.builder@harborpine.example", f"team_{slug}_ops")


def owner_of(public: httpx.Client, slug: str) -> dict[str, str]:
    return sign_in(public, f"{slug}.owner@harborpine.example", f"team_{slug}_sec")


def holder(public: httpx.Client) -> dict[str, str]:
    """The install account's Owner, who holds the install right."""
    return sign_in(public, HOLDER, HOLDER_TEAM)


def model_call(tenant: str, alias: str = "default", key: str = AGENTS_KEY, **extra: Any) -> dict[str, Any]:
    """The arguments of a chat call a service makes for `tenant` on its own model key."""
    body = {"model": alias, "messages": [{"role": "user", "content": "Summarise claim CLM-77"}], **extra}
    return {"json": body, "headers": {"Authorization": f"Bearer {key}", "X-Tenant-Id": tenant}}


def shared_settings(fake_v1: str, *, signup: bool = False, agents_port: int | None = None) -> dict[str, str]:
    """models-service's settings for an install whose model is the fake: platform sign-in, the model's address and id,
    its price by alias (default only, so `assistant` is the install's unpriced alias), and public sign-up as asked."""
    out = {
        **AUTH,
        **MODE,
        "OPENAI_API_BASE": fake_v1,
        "OPS_PROVIDER_MODEL_ID": MODEL_ID,
        "OPS_PRICES": json.dumps({"default": PRICE}),
    }
    if agents_port is not None:
        out["OPS_AGENTS_URL"] = f"http://127.0.0.1:{agents_port}"
    if signup:
        out |= {
            "OPS_PUBLIC_SIGNUP": "true",
            "OPS_MAIL_PROVIDER": "fake",
            "OPS_MAIL_FAKE_OUT_DIR": tempfile.mkdtemp(prefix="fake-mail-"),
        }
    return out


@contextmanager
def models_with(fake_v1: str, *, signup: bool = False, agents_port: int | None = None) -> Generator[str]:
    with models(shared_settings(fake_v1, signup=signup, agents_port=agents_port)) as base:
        yield base


def received(fake_v1: str) -> list[dict[str, Any]]:
    """What a fake OpenAI has been asked, oldest first."""
    r = httpx.get(fake_v1.removesuffix("/v1") + "/received", timeout=10)
    check("fake lists what it received (200)", r.status_code == 200, r.text[:200])
    return list(r.json()) if r.status_code == 200 else []


def code_of(r: httpx.Response) -> str:
    try:
        return str(r.json().get("error", {}).get("code") or "")
    except ValueError:
        return ""


if __name__ == "__main__":
    # `python docs/usecases/lib/shared_default.py account <slug> <tenant>`: how a ui use case writes an account.
    import sys

    if len(sys.argv) != 4 or sys.argv[1] != "account":
        raise SystemExit("usage: shared_default.py account <slug> <tenant>")
    done = make_account(sys.argv[2], sys.argv[3])
    sys.stdout.write(done.stdout + done.stderr)
    raise SystemExit(done.returncode)
