# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1321 every publish decision is in the audit log, cli layer:
docs/usecases/agents-service/every-publish-decision-is-in-the.md, steps 8 and 9. The same two publishes with `opsai` as
a person types it: `agents publish` as the builder, `tasks decide` as the reviewer, `audit export --view publishes` as
the team's admin. No model is called."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import sys
from typing import Any

from publish_trail import VIEW, WHY, expected, settled, two_agents_to_review
from usecase_harness import ROOT, check, finish, scratch

sys.path[:0] = [str(ROOT / "sdk" / "python" / "src"), str(ROOT / "scripts")]
import api_as
from ops_ai.cli import main as opsai

for svc, url in api_as.addresses("local").items():
    os.environ.setdefault(f"OPS_{svc.upper()}_PORT", url.rsplit(":", 1)[1])
os.chdir(ROOT)


def typed(role: str, *words: str) -> str:
    """What `opsai <words> --as <role>` prints; what it says on a refusal stays in the run's own output."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        opsai([*words, "--as", role])
    return out.getvalue()


def answer(role: str, *words: str) -> dict[str, Any]:
    printed = typed(role, *words, "--json")
    return json.loads(printed) if printed.lstrip().startswith("{") else {}


with scratch() as run, two_agents_to_review(run) as asked:
    yes, no = (answer("builder", "agents", "publish", aid) for aid, _ in (asked.approved, asked.rejected))
    ended = [
        answer("approver", "tasks", "decide", str(yes.get("id")), "approved").get("status"),
        answer("approver", "tasks", "decide", str(no.get("id")), "rejected", "--reason", WHY).get("status"),
    ]
    check(
        "8 opsai asks for both publishes, approves one and rejects one",
        [yes.get("status"), no.get("status"), *ended] == ["pending", "pending", "approved", "rejected"],
        (yes, no, ended),
    )
    seen = settled(asked, lambda: list(csv.DictReader(io.StringIO(typed("admin", "audit", "export", "--view", VIEW)))))
    check("9 the exported log names who took each step, on what and why", seen == expected(asked), seen)

finish()
