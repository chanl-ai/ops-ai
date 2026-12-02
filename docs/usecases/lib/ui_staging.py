"""What a ui script on staging asks of the Python harness (packages/usecase-runner/src/harness.ts uiTarget), so the
refusals, the role accounts and the cleanup are the ones the api layer uses:
  ui_staging.py guard <script>          exits non-zero with the guard's message unless the host and the script pass
  ui_staging.py account <script> <role> prints {"email","password","team"} of the role's staging account as JSON
  ui_staging.py sweep <prefix>          deletes (or archives) what the prefix made in the roles team, with its counts"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import usecase_harness as h
from deployed_guard import host_refusal, script_refusal


def guard(script: str) -> None:
    reason = host_refusal(h.BASE_URL, h.os.environ.get(h.STAGING_HOST_VAR)) or script_refusal(
        script, (h.USECASES / "README.md").read_text()
    )
    if not reason and "uiTarget(" not in Path(script).read_text():
        reason = f"{Path(script).name} does not take its target from uiTarget, so it would call local addresses"
    if reason or h.OPS_ENV != "staging":
        raise SystemExit(f"FAIL refused by the deployed-host guard: {reason or 'OPS_ENV is not staging'}")
    h._GUARDED = True  # pyright: ignore[reportPrivateUsage]


def main() -> None:
    cmd, *rest = sys.argv[1:]
    if cmd == "sweep":
        h._GUARDED = True  # pyright: ignore[reportPrivateUsage]  # the script that asked was guarded when it started
        from page_staging import sweep

        sweep(rest[0])
        return
    guard(rest[0])
    if cmd == "account":
        import importlib.util

        spec = importlib.util.spec_from_file_location("role_accounts", h.ROOT / "deploy" / "fly" / "role_accounts.py")
        assert spec and spec.loader
        accounts = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = accounts
        spec.loader.exec_module(accounts)
        who = accounts.deployed_account(accounts.read_env(accounts.roles_file()), rest[1])
        if who is None:
            raise SystemExit(f"FAIL no staging account for {rest[1]}; fix: {accounts.SEED_FIX}")
        print(json.dumps({"email": who.email, "password": who.password, "team": who.team}))


if __name__ == "__main__":
    main()
