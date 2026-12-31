# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Give a team written templates from files, through POST /v1/files/written/templates/import.

    make templates-load AS=<admin or builder> [TEAM=] [FILES='a.json b.json'] [ENV=staging]

Each file is one template, as `GET /v1/files/written/templates/{id}/source` answers it. Without FILES the ones in
scripts/sample-team/templates are sent. A second run changes nothing, a file with a higher `version` updates the team's
template, and one the team changed itself stays."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import api_as

SHIPPED = Path(__file__).resolve().parent / "sample-team" / "templates"


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="*", type=Path)
    p.add_argument("--as", dest="role", default="admin")
    p.add_argument("--env", choices=("local", "staging"), default="local")
    p.add_argument("--team")
    args = p.parse_args(argv)
    sent = [json.loads(path.read_text()) for path in args.files or sorted(SHIPPED.glob("*.json"))]
    call = ["api", "POST", "/v1/files/written/templates/import", "--as", args.role, "--env", args.env]
    return api_as.main(
        [*call, "--body", json.dumps({"templates": sent}), *(["--team", args.team] if args.team else [])]
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
