"""`opsai risk`: AI Risk in the acting team, as the console's risk pages show it. `lines` lists the team's business
lines and adds one (adding needs team.manage), the same list New project picks from and Settings, AI Risk keeps."""

from __future__ import annotations

import argparse

from ops_ai import OpsAI

from .common import client, emit, parser, refuse, verb_options


def main(argv: list[str]) -> int:
    ap = parser("opsai risk", "AI Risk: lines.")
    areas = ap.add_subparsers(dest="area", required=True)
    lines = areas.add_parser("lines", help="the team's business lines").add_subparsers(dest="verb", required=True)
    common = [verb_options()]
    lines.add_parser("list", parents=common, help="the team's business lines, in the order they were added")
    lines.add_parser("add", parents=common, help="add a business line (team.manage)").add_argument("name")
    ns = ap.parse_args(argv)
    try:
        return _dispatch(ns, client(ns))
    except Exception as exc:
        return refuse(exc)


def _dispatch(ns: argparse.Namespace, ops: OpsAI) -> int:
    platform = ops.raw.platform
    if ns.verb == "add":
        shown = platform.risk_add_business_line({"name": ns.name})
        return emit(ns, shown, text="\n".join(shown["data"]))
    shown = platform.risk_business_lines()
    return emit(ns, shown, text="\n".join(shown["data"]) or "No business lines yet.")
