"""`opsai audit export`: the acting team's audit log as a CSV or JSON lines file, with the Audit page's filters.
Needs audit view; past the export limit the server refuses and names it, so narrow --from and --to. Each export
is itself recorded in the audit log."""

from __future__ import annotations

import sys
from pathlib import Path

from .common import client, parser, refuse, verb_options

VIEWS = ["all", "changes", "publishes", "access", "deletions", "sign_ins"]


def main(argv: list[str]) -> int:
    ap = parser("opsai audit", "The team's audit log.")
    verbs = ap.add_subparsers(dest="verb", required=True)
    export = verbs.add_parser("export", parents=[verb_options()], help="save the audit log as a file (audit view)")
    export.add_argument("--format", choices=["csv", "jsonl"], default="csv")
    export.add_argument("--view", choices=VIEWS, help="one of the Audit page's views")
    export.add_argument("--action", help="one action, such as member.invite")
    export.add_argument("--actor", help="the user id who acted")
    export.add_argument("--target-kind", help="what was acted on, such as member or api_key")
    export.add_argument("--from", dest="since", help="first moment, ISO time")
    export.add_argument("--to", dest="until", help="moment after the last, ISO time")
    export.add_argument("--out", help="the file to write; default the standard output")
    ns = ap.parse_args(argv)
    try:
        text = client(ns).raw.platform.audit_export(
            format=ns.format,
            view=ns.view,
            action=ns.action,
            actor=ns.actor,
            target_kind=ns.target_kind,
            from_=ns.since,
            to=ns.until,
        )
    except Exception as exc:
        return refuse(exc)
    if ns.out:
        Path(ns.out).write_text(text, encoding="utf-8")
        sys.stderr.write(f"Saved {ns.out}\n")
    else:
        sys.stdout.write(text)
    return 0
