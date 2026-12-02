"""uc-967 one caller cannot spend everyone's limits, api layer:
docs/usecases/platform-service/one-caller-cannot-spend-everyone-s.md.

Part 1 runs the Apps stack (docs/usecases/lib/apps_walk.py) with the per-caller limit set to two calls a minute; every
call is a gateway call as agents-service makes it for a run a person started, carrying the acting-for token
platform-service signs for that person. Part 2 runs platform-service alone with the per-address limit set to six wrong
passwords; its trusted proxy is loopback, so each sign-in names its source address in X-Forwarded-For. No model call."""

from __future__ import annotations

from typing import Any

from apps_walk import apps_stack
from usecase_harness import check, data, finish, platform

JAMES, MAYA = "j.richardson@harborpine.example", "m.okafor@harborpine.example"
PRIYA, RAVI = "p.shah@harborpine.example", "r.menon@harborpine.example"
PER_CALLER, PER_ADDRESS = 2, 6
TOOL, RECORD = "header_key_get_record", {"id": "rec-1042"}
WRONG, RIGHT = "not the password at all", "northfield-demo"
# Two documentation-range addresses: the clinic's office and a branch across town.
OFFICE, BRANCH = "203.0.113.24", "198.51.100.7"


def refusal(r: Any) -> tuple[int, str]:
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    return r.status_code, str((body.get("error") or {}).get("code") or "")


with apps_stack(tools_env={"OPS_TOOLS_RATE_PER_CALLER_PER_MIN": str(PER_CALLER)}) as w:
    w.turn_on("admin", "test.header-key", credentials={"key": w.m["secrets"]["key"]})

    # 1. James's run reads a record twice, his limit for the minute.
    james = [w.call(TOOL, args=RECORD, acting_for=JAMES) for _ in range(PER_CALLER)]
    check(
        "1 James's first two reads run (200)",
        [r.status_code for r in james] == [200] * PER_CALLER,
        [r.text[:160] for r in james],
    )

    # 2. His third read in the minute is refused, naming his own limit.
    over = w.call(TOOL, args=RECORD, acting_for=JAMES)
    details = ((over.json().get("error") or {}).get("details") or {}) if over.status_code == 429 else {}
    check(
        "2 James's third read is refused 429 RATE_LIMITED at his limit of two",
        refusal(over) == (429, "RATE_LIMITED") and details.get("limit") == PER_CALLER,
        over.text[:200],
    )

    # 3. Maya, in the same team, reads the same record: James's limit is his alone.
    maya = w.call(TOOL, args=RECORD, acting_for=MAYA)
    output = (data(maya) or {}).get("output") or {}
    check(
        "3 Maya's read runs while James is held (200, the record comes back)",
        maya.status_code == 200 and (output.get("record") or {}).get("id") == "rec-1042",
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
