"""uc-967 one caller cannot spend everyone's limits, api layer:
docs/usecases/platform-service/one-caller-cannot-spend-everyone-s.md.

Part 1 runs platform-service and tools-service (platform sign-in) with the per-caller limit set to two calls a minute;
every call is a gateway call as agents-service makes it for a run a person started, carrying the acting-for token
platform-service signs for that person, to the seeded core-banking read that answers from its stub. Part 2 runs platform-service alone with the per-address limit set to six wrong
passwords; its trusted proxy is loopback, so each sign-in names its source address in X-Forwarded-For. No model call."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import httpx
from usecase_harness import (
    PLATFORM_INTERNAL_PORT,
    PLATFORM_PORT,
    as_role,
    check,
    data,
    finish,
    in_team,
    platform,
    service_headers,
    tools,
)

AUTH = {
    "OPS_AUTH_MODE": "platform",
    "OPS_PLATFORM_URL": f"http://127.0.0.1:{PLATFORM_PORT}",
    "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
}

# The seeded core-banking module belongs to the Platform team, whose people are Tomas and Wanjiru.
TOMAS, WANJIRU = "t.reyes@harborpine.example", "w.kamau@harborpine.example"
JAMES, MAYA = "j.richardson@harborpine.example", "m.okafor@harborpine.example"
PRIYA, RAVI = "p.shah@harborpine.example", "r.menon@harborpine.example"
PER_CALLER, PER_ADDRESS = 2, 6
TEAM = "team_platform"
TOOL, RECORD = "get_customer_profile", {"customerId": "CUS-118842"}
WRONG, RIGHT = "not the password at all", "northfield-demo"
# Two documentation-range addresses: the clinic's office and a branch across town.
OFFICE, BRANCH = "203.0.113.24", "198.51.100.7"


def refusal(r: Any) -> tuple[int, str]:
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    return r.status_code, str((body.get("error") or {}).get("code") or "")


def read_as(gw: httpx.Client, inner: httpx.Client, tenant: str, email: str) -> httpx.Response:
    """A read as agents-service makes it for a run `email` started in Platform, with the acting-for token
    platform-service signs for that person; the gateway never takes the person from the body."""
    minted = inner.post(
        "/v1/acting-for-tokens",
        json={"email": email},
        headers=service_headers("platform", tenant=tenant, service="agents", team=TEAM),
    )
    headers = service_headers("tools", tenant=tenant, service="agents", team=TEAM) | in_team(TEAM)
    headers["X-Acting-For"] = str((data(minted) or {}).get("token") or "")
    body = {"tool": TOOL, "input": RECORD, "key": uuid4().hex, "runContext": {"environment": "live"}}
    return gw.post("/v1/calls", json=body, headers=headers)


with (
    platform() as (api, inner),
    tools({**AUTH, "OPS_TOOLS_RATE_PER_CALLER_PER_MIN": str(PER_CALLER)}) as gw,
):
    me = data(api.get("/v1/me", headers=as_role(api, "admin", "team_ops"))) or {}
    tenant = str(me.get("tenantId") or (me.get("principal") or {}).get("tenantId") or "")

    # 1. Tomas's run reads a customer twice, his limit for the minute.
    james = [read_as(gw, inner, tenant, TOMAS) for _ in range(PER_CALLER)]
    check(
        "1 Tomas's first two reads run (200)",
        [r.status_code for r in james] == [200] * PER_CALLER,
        [r.text[:160] for r in james],
    )

    # 2. His third read in the minute is refused, naming his own limit.
    over = read_as(gw, inner, tenant, TOMAS)
    details = ((over.json().get("error") or {}).get("details") or {}) if over.status_code == 429 else {}
    check(
        "2 Tomas's third read is refused 429 RATE_LIMITED at his limit of two",
        refusal(over) == (429, "RATE_LIMITED") and details.get("limit") == PER_CALLER,
        over.text[:200],
    )

    # 3. Wanjiru, in the same team, reads the same customer: Tomas's limit is his alone.
    maya = read_as(gw, inner, tenant, WANJIRU)
    check(
        "3 Wanjiru's read runs while Tomas is held (200, the stub answers)",
        maya.status_code == 200 and (data(maya) or {}).get("ok") is True,
        maya.text[:200],
    )

with platform(env={"OPS_SIGNIN_ADDRESS_MAX_FAILURES": str(PER_ADDRESS)}) as (api, _):

    def sign_in(email: str, password: str, address: str) -> Any:
        body = {"email": email, "password": password}
        return api.post("/v1/auth/sign-in", json=body, headers={"X-Forwarded-For": address})

    # 4. From the office, someone guesses passwords for three people, two each: no one person is locked.
    guesses = [sign_in(email, WRONG, OFFICE) for email in (JAMES, MAYA, RAVI) for _ in range(2)]
    check(
        "4 the six wrong passwords from the office are each refused 401 until the last, which locks it (429)",
        [r.status_code for r in guesses] == [401] * (PER_ADDRESS - 1) + [429],
        [refusal(r) for r in guesses],
    )

    # 5. Locked, the office is refused whatever email it names, even with the right password.
    refused = sign_in(PRIYA, RIGHT, OFFICE)
    check(
        "5 Priya's right password from the office is refused 429 signin_locked with a Retry-After",
        refusal(refused) == (429, "signin_locked") and int(refused.headers.get("Retry-After", "0")) > 0,
        refused.text[:200],
    )

    # 6. The lock is the office's, not Priya's: from the branch she signs in.
    branch = sign_in(PRIYA, RIGHT, BRANCH)
    check(
        "6 Priya signs in from the branch (200)",
        branch.status_code == 200 and bool((data(branch) or {}).get("token")),
        branch.text[:200],
    )

finish()
