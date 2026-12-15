"""`opsai risk`: AI Risk in the acting team, as the console's risk pages show it. `lines` lists the team's business
lines and adds one (adding needs team.manage), the same list New project picks from and Settings, AI Risk keeps.
`owners` lists the team's people who can own a project, with the user id a create's `owner` takes."""

from __future__ import annotations

import argparse

from ops_ai import OpsAI

from .common import client, emit, parser, refuse, verb_options


def main(argv: list[str]) -> int:
    ap = parser("opsai risk", "AI Risk: lines and owners.")
    areas = ap.add_subparsers(dest="area", required=True)
    lines = areas.add_parser("lines", help="the team's business lines").add_subparsers(dest="verb", required=True)
    common = [verb_options()]
    lines.add_parser("list", parents=common, help="the team's business lines, in the order they were added")
    lines.add_parser("add", parents=common, help="add a business line (team.manage)").add_argument("name")
    owners = areas.add_parser("owners", parents=common, help="the team's people who can own a project")
    owners.add_argument("--search", help="part of a name or email")
    ns = ap.parse_args(argv)
    try:
        return _dispatch(ns, client(ns))
    except Exception as exc:
        return refuse(exc)


def _dispatch(ns: argparse.Namespace, ops: OpsAI) -> int:
    platform = ops.raw.platform
    if ns.area == "owners":
        found = platform.risk_owner_options(search=ns.search)
        rows = [f"{o['id']}  {o['label']}  {o.get('hint') or ''}".rstrip() for o in found["data"]]
        return emit(ns, found, text="\n".join(rows) or "No one in this team matches.")
    if ns.verb == "add":
        shown = platform.risk_add_business_line({"name": ns.name})
        return emit(ns, shown, text="\n".join(shown["data"]))
    shown = platform.risk_business_lines()
    return emit(ns, shown, text="\n".join(shown["data"]) or "No business lines yet.")
