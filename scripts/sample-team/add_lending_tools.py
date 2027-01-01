#!/usr/bin/env python3
"""Adds the loan demo to Small Business Lending on this machine: the bank's loan routes as a module the team owns, the
payment calculator, the bank's key, the person who builds, the Loan proposal template, the two ways to a proposal as
skills with steps, and the assistant that follows them, which becomes the team's default. lending-tools.json holds
what is added; `--data wealth-tools.json` adds the investment proposal demo to Wealth Advisory in the same way, from
the file of that name beside it. A second run finds it all and makes nothing. The team's own people come
from `make sample-teams`, which runs first.

It adds a person with the sample password, so it runs only against an address on this machine and only with a yes
that names the team. A tunnel also has such an address: check where it leads first.

    python3 scripts/sample-team/add_lending_tools.py --yes-add-to "Small Business Lending"
        [--data lending-tools.json] [--origin http://localhost:3016] [--admin-env .run/dev-admin.env]
        [--model assistant]

Each step is the first-team installer's own (sample_team.py, videos/demo_team.py)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import cast

import httpx

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path[:0] = [str(SCRIPTS), str(SCRIPTS / "videos")]

from demo_team import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    admin_login,  # pyright: ignore[reportUnknownVariableType]
    ensure_module,  # pyright: ignore[reportUnknownVariableType]
)
from sample_team import (  # noqa: E402
    FAILED,
    MANIFEST,
    SECURITY_TEAM,
    data,
    ensure_agents,
    ensure_code_modules,
    ensure_default_agent,
    ensure_egress,
    ensure_members,
    ensure_skills,
    ensure_team,
    ensure_team_secret,
    local,
    say,
    service_urls,
    sign_in,
)

DATA = HERE / "lending-tools.json"
TEMPLATES = HERE / "templates"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    console = f"http://localhost:{os.environ.get('OPS_CONSOLE_PORT', '3016')}"
    run_dir = Path(os.environ.get("OPS_RUN_DIR") or SCRIPTS.parent / ".run")
    ap.add_argument("--origin", default=console, help=f"the install's address on this machine (default {console})")
    ap.add_argument("--admin-env", type=Path, default=run_dir / "dev-admin.env")
    ap.add_argument("--data", default=DATA.name, help=f"the file beside this script (default {DATA.name})")
    ap.add_argument("--yes-add-to", metavar="TEAM", help="the team's name, to say yes to adding to it")
    ap.add_argument("--model", default="assistant", help="the model name the assistant answers on")
    args = ap.parse_args()

    spec = json.loads((HERE / args.data).read_text())
    named = spec["team"]["name"]
    # Both before any password is sent.
    if args.yes_add_to != named:
        raise SystemExit(f'add_lending_tools: say --yes-add-to "{named}" to add its tools, key and person')
    if httpx.URL(args.origin).host not in {"127.0.0.1", "localhost"}:
        raise SystemExit("add_lending_tools: the address must be on this machine")
    urls = service_urls(args.origin)
    email, password = cast("tuple[str, str]", admin_login(args.admin_env))
    admin = sign_in(urls, email, password)
    # An address here may still answer for services elsewhere.
    if not local(admin):
        raise SystemExit("add_lending_tools: the services are not on this machine")
    team = ensure_team(admin, spec["team"])
    admin = sign_in(urls, email, password, team)
    # The dev seed's password, as the installer uses for its people.
    people_password = os.environ.get("OPS_PLATFORM_DEMO_PASSWORD") or "northfield-demo"
    ensure_members(admin, team, [(m["email"], m["role"]) for m in spec["members"]], people_password)
    # An invitation changes the team's permissions, so sessions from before it are refused.
    admin = sign_in(urls, email, password, team)
    builder = sign_in(urls, spec["members"][0]["email"], people_password, team)
    ensure_egress(admin, json.loads(MANIFEST.read_text())["fakes"])
    for secret in spec["secrets"]:
        ensure_team_secret(admin, team, secret["name"], secret["value"])
    for module in spec["toolModules"]:
        ensure_module(builder, admin, module)
    ensure_code_modules(builder, sign_in(urls, email, password, SECURITY_TEAM), spec["codeModules"])
    sent = [json.loads((TEMPLATES / name).read_text()) for name in spec["templates"]]
    data(builder("files").post("/v1/files/written/templates/import", json={"templates": sent}))
    say("SENT", "templates", ", ".join(t["name"] for t in sent))
    pins = {"skills": ensure_skills(builder, admin, spec["skills"]), "guardrails": {}}
    agents = ensure_agents(builder, admin, spec["agents"], {}, args.model, pins=pins)
    ensure_default_agent(admin, agents, spec["defaultAgent"])
    print(f"\n{len(FAILED)} failed", flush=True)
    return len(FAILED)


if __name__ == "__main__":
    sys.exit(main())
