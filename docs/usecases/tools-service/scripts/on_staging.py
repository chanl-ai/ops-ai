"""Sign-in for the tools use cases that check an outcome on the staging app (OPS_USECASE_BASE_URL): each role is its
account in staging-roles.env (deploy/fly/role_accounts.py), signed in through the real password sign-in, acting in
the roles team only. Nothing here starts a service or reads a database."""

from __future__ import annotations

import importlib.util
import sys
from typing import Any

import httpx
from usecase_harness import BASE_URL, ROOT, _deployed_guard

_SESSIONS: dict[str, dict[str, Any]] = {}


def _accounts() -> Any:
    spec = importlib.util.spec_from_file_location("role_accounts", ROOT / "deploy" / "fly" / "role_accounts.py")
    if spec is None or spec.loader is None:
        raise SystemExit("FAIL deploy/fly/role_accounts.py cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules["role_accounts"] = module  # its dataclasses look their module up by name
    spec.loader.exec_module(module)
    return module


def as_role(role: str, service: str) -> httpx.Client:
    """A client for one service on staging, signed in as the role's account in the roles team. The outcome these
    use cases check is the deployed one, so a run without OPS_USECASE_BASE_URL is a FAIL, not a skip."""
    if not BASE_URL:
        raise SystemExit(
            "FAIL this use case runs on the staging app: set OPS_USECASE_BASE_URL and OPS_USECASE_STAGING_HOST"
        )
    _deployed_guard()
    if role not in _SESSIONS:
        accounts = _accounts()
        who = accounts.deployed_account(accounts.read_env(accounts.roles_file()), role)
        if who is None:
            raise SystemExit(f"FAIL no staging account for {role} in {accounts.roles_file()}")
        r = httpx.post(
            f"{BASE_URL}/api/platform/v1/auth/sign-in", json={"email": who.email, "password": who.password}, timeout=30
        )
        if r.status_code != 200:
            raise SystemExit(f"FAIL the {role} staging account cannot sign in ({r.status_code})")
        _SESSIONS[role] = {"token": r.json()["data"]["token"], "team": who.team}
    s = _SESSIONS[role]
    return httpx.Client(
        base_url=f"{BASE_URL}/api/{service}",
        headers={"Authorization": f"Bearer {s['token']}", "X-Team-Id": s["team"]},
        timeout=60,
    )


def rows(res: httpx.Response) -> list[dict[str, Any]]:
    """The items of a list answer, whether the service pages them ({data: {data: [...]}}) or not."""
    body = res.json().get("data") if res.status_code == 200 else None
    if isinstance(body, dict):
        body = body.get("data")
    return body if isinstance(body, list) else []
