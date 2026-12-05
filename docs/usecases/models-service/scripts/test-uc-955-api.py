"""uc-955, api layer: docs/usecases/models-service/a-key-at-its-spending-cap.md, steps 1-4.

A key's budget is set from what one short call really costs on this run's model: three and a half calls' worth, so a
call held at a few tokens fits and one held at the 4,096-token default ceiling cannot.
"""

from __future__ import annotations

import secrets
from decimal import Decimal

import httpx
from usecase_harness import check, data, every_page, finish, models, service_headers

SERVICE = service_headers("models")
CHAT = "/v1/models/chat/completions"
LOCAL = {"X-Tenant-Id": "local"}


def call(client: httpx.Client, key: str, **extra: object) -> httpx.Response:
    body = {"model": "bank-standard", "messages": [{"role": "user", "content": "Summarise the dispute for DSP-2210"}]}
    return client.post(CHAT, json={**body, **extra}, headers={"Authorization": f"Bearer {key}", **LOCAL})


def code_of(r: httpx.Response) -> str:
    try:
        return str(r.json().get("error", {}).get("code") or "")
    except ValueError:
        return ""


with models() as base, httpx.Client(base_url=base, timeout=60) as m:

    def issue(budget: str) -> tuple[str, str]:
        key_id = f"purpose:uc-955-{secrets.token_hex(3)}"
        made = m.post("/v1/models/keys", json={"id": key_id, "kind": "purpose", "budget": budget}, headers=SERVICE)
        return key_id, str(data(made)["secret"])

    # What one call asking for one reply token costs, read from the call log of a key with room to spare.
    probe_id, probe = issue("5")
    first = call(m, probe, max_tokens=1)
    rows = every_page(m, "/v1/models/calls", headers=SERVICE, keyId=probe_id)
    one_call = Decimal(str(rows[0]["cost"])) if rows else Decimal(0)
    check("0 a call is priced on this run's model", first.status_code == 200 and one_call > 0, (first.text[:200], rows))

    budget = one_call * Decimal("3.5")
    key_id, secret = issue(str(budget))

    short = call(m, secret, max_tokens=1)
    check("1 a call that asks for one reply token fits the budget and is answered", short.status_code == 200, short.text[:200])

    unlimited = call(m, secret)
    check(
        "2 a call with no reply limit could pass the budget and is refused before the provider is called",
        unlimited.status_code == 429 and code_of(unlimited) == "key_budget_exhausted",
        (unlimited.status_code, unlimited.text[:300]),
    )
    rows = every_page(m, "/v1/models/calls", headers=SERVICE, keyId=key_id)
    check(
        "3 the refusal is in the call log and the refused call cost nothing",
        sorted(r["outcome"] for r in rows) == ["denied", "ok"] and sum(Decimal(str(r["cost"])) for r in rows) == one_call,
        rows,
    )

    # Two more short calls in a row: each call's hold is freed when it settles, or a third would find the budget held.
    again = [call(m, secret, max_tokens=1).status_code for _ in range(2)]
    check("4 each settled call frees its hold, so calls one after another keep being answered", again == [200, 200], again)

finish()
