"""uc-1000, sdk layer (test-uc-1000-api.py is the api layer, test-uc-1000-ui.mjs the screens): the AI Risk calls a
script makes with the Python SDK, as the team's admin. Business lines: the team's list is read, a line is added once
whatever its case, and the list is put back as it was. On a running stack with risk_area on
(`make up OPS_FLAGS=risk_area`, `OPS_PORT_OFFSET` for a lane)."""

from __future__ import annotations

import secrets
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
import api_as  # noqa: E402
from ops_ai import OpsAI  # noqa: E402

failures: list[str] = []


def check(label: str, ok: bool, seen: Any = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {label}" + ("" if ok else f": {str(seen)[:300]}"))
    if not ok:
        failures.append(label)


def main() -> int:
    urls = api_as.addresses("local")
    session = api_as.token("local", "admin", urls)
    line = f"Use case line {secrets.token_hex(2)}"
    # Signed in through the SDK, so a token a policy write makes stale is renewed as a real client renews it.
    email, password = api_as.credentials("local", "admin")
    with OpsAI.sign_in(email, password, base_url=urls["platform"], services=urls, team=session.get("team")) as ops:
        risk = ops.raw.platform
        before = risk.risk_business_lines()["data"]
        try:
            added = risk.risk_add_business_line({"name": line})["data"]
            check("1 a business line added through the SDK is in the team's list", added == [*before, line], added)
            again = risk.risk_add_business_line({"name": line.upper()})["data"]
            check("2 adding it again in another case keeps one", again == added, again)
            check("3 the list read back is the list the add answered", risk.risk_business_lines()["data"] == added)
        finally:
            risk.policies_set_policy("riskBusinessLines", {"value": before})
        me = ops.raw.platform.me_get()["user"]
        owners = risk.risk_owner_options(search=me["email"])["data"]
        found = [o["id"] for o in owners]
        check("4 the owner picker finds the signed-in admin by email, keyed by user id", found == [me["id"]], owners)
        name = f"Use case pricing model {secrets.token_hex(2)}"
        system = {"name": name, "kind": "model", "provider": "Orbit Telematics", "model": "scoring-api", "usesAi": True}
        made = risk.risk_create_project({**system, "version": "v5"})
        try:
            listed = risk.risk_inventory(search=name)["data"]
            check("5 an AI system added through the SDK is in the inventory as added", [
                (e["id"], e["source"], e["version"]) for e in listed
            ] == [(made["id"], "added", "v5")], listed)
            entry = risk.risk_inventory_entry(made["id"])
            check("6 its entry keeps the provider and model", (entry["provider"], entry["model"]) == (
                "Orbit Telematics", "scoring-api"), entry)
            providers = [o["id"] for o in risk.risk_provider_options(search="Orbit")["data"]]
            check("7 the provider picker offers the team's provider", "Orbit Telematics" in providers, providers)
        finally:
            risk.risk_delete_project(made["id"])
    print(f"uc-1000 sdk: {'PASS' if not failures else 'FAIL ' + ', '.join(failures)}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
