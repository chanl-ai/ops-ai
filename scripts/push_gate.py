#!/usr/bin/env python3
"""A branch is pushed only when its card has an approved plan and an architecture review, read from cl.

  push_gate.py <branch> [<local-branch> [<head sha>]]     exit 0 allow, 1 refuse (one line naming the fix)
  push_gate.py card <branch>                 print the card id the branch is linked to

Called by .githooks/pre-push for every branch that is not main, develop, release/*, hotfix/* or dependabot/*. The
link from branch to card is `git config branch.<branch>.card <id>` in the clone (scripts/lane.sh --card writes it), so
no card id appears in a branch name, a pull request or a commit. cl's own state decides:
- plan approved: `plan.approvedBy` is set, or the plan touches no shared part (`gated` empty) and is not waiting for the
  owner: cl's own claim rule;
- architecture review: the card's last review event is `review-approve` (`cl review <id> approve`), not `review-
  changes`.
A branch whose own commits (against the merge base with origin/develop) change only documents, or that only merges
origin/develop, needs no card; agent guides, skills, workflow prompts, use-case pages and CLAUDE.md keep the gate.
cl unreachable or unreadable refuses the push: the gate never guesses. OPS_CL names another cl program (tests).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

PROJECT = "ops-ai"
EXIT_NO_CARD = (
    "push_gate: branch {b} has no card link; run `git config branch.{b}.card <card id>` "
    "(or create the lane with scripts/lane.sh --card <id>), then push again"
)


def cl_story(card: str) -> dict[str, Any]:
    cl = os.environ.get("OPS_CL", "cl")
    try:
        done = subprocess.run(
            [cl, "--project", PROJECT, "story", "read", card, "--json"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f"cannot run cl ({e})") from e
    if done.returncode != 0:
        lines = (done.stderr or done.stdout).strip().splitlines()
        raise RuntimeError("cl failed: " + (lines[-1] if lines else f"exit {done.returncode}"))
    try:
        data = json.loads(done.stdout)["data"]
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError("cl answered something unreadable") from e
    if not isinstance(data, dict):
        raise RuntimeError("cl answered no card")
    return data


def plan_approved(story: dict[str, Any]) -> bool:
    """cl's claim rule (packages/engine/src/workflow.ts): `approvedBy` is set, or the plan touches no shared part and is
    not waiting for the owner, which cl records as claimable with the owner reviewing the result."""
    plan = story.get("plan") or {}
    if plan.get("approvedBy"):
        return True
    return bool(plan) and plan.get("gated") == [] and story.get("wait") != "plan"


def problems(story: dict[str, Any]) -> list[str]:
    out = []
    if not plan_approved(story):
        out.append("the plan is not approved (the owner or orchestrator approves it in cl)")
    verdicts = [
        e.get("action") for e in story.get("events") or [] if e.get("action") in ("review-approve", "review-changes")
    ]
    if not verdicts or verdicts[-1] != "review-approve":
        out.append("no approving architecture review is recorded (a separate reviewer runs `cl review <id> approve`)")
    return out


def card_for(*branches: str) -> str:
    for b in branches:
        if not b:
            continue
        done = subprocess.run(
            ["git", "config", "--get", f"branch.{b}.card"], capture_output=True, text=True, check=False
        )
        if done.returncode == 0 and done.stdout.strip():
            return done.stdout.strip()
    return ""


def log_decision(branch: str, card: str, outcome: str) -> None:
    """One line per decision in the user's state folder; the flow score counts first pushes that were refused from
    it."""
    path = Path(os.environ.get("OPS_GATE_LOG", Path.home() / ".local/state/ops-ai/push-gate.log"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(f"{int(time.time())} {branch} {card or '-'} {outcome}\n")
    except OSError:
        pass


DOC_FILE = re.compile(r"(^docs/.*|.*\.md)$")
GUARDED = re.compile(r"(^[.]claude/(agents|skills)/|^\.github/prompts/|^docs/usecases/|(^|/)CLAUDE\.md$)")


def docs_only(files: list[str]) -> bool:
    """True when every file is a document (docs/** or *.md), except agent guides and CLAUDE.md, which keep the gate."""
    return all(DOC_FILE.match(f) and not GUARDED.search(f) for f in files)


def own_changes(head: str) -> list[str] | None:
    """Files the pushed head changes against its merge base with origin/develop, a rename listed as a delete and an
    add: a merge of develop adds nothing of its own, and a rename of code to a document still shows the code path.
    None when origin/develop or the head is unknown (the gate then applies)."""
    base = subprocess.run(["git", "merge-base", head, "origin/develop"], capture_output=True, text=True, check=False)
    if base.returncode or not base.stdout.strip():
        return None
    done = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", base.stdout.strip(), head],
        capture_output=True,
        text=True,
        check=False,
    )
    return [f for f in done.stdout.splitlines() if f] if done.returncode == 0 else None


def gate(remote_branch: str, local_branch: str = "", head: str = "") -> tuple[int, str]:
    # A docs-only branch and a branch that only merges develop change no behaviour: no plan to approve.
    files = own_changes(head) if head else None
    if files is not None and docs_only(files):
        return 0, ""
    card = card_for(local_branch, remote_branch)
    if not card:
        log_decision(remote_branch, "", "no-card")
        return 1, EXIT_NO_CARD.format(b=remote_branch)
    try:
        story = cl_story(card)
    except RuntimeError as e:
        log_decision(remote_branch, card, "cl-down")
        return 1, f"push_gate: refused, {e}; check that cl is running, then push again"
    found = problems(story)
    if found:
        log_decision(remote_branch, card, "refused")
        return 1, f"push_gate: card {card} for {remote_branch}: " + "; ".join(found)
    log_decision(remote_branch, card, "allowed")
    return 0, ""


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[1] == "card":
        print(card_for(argv[2]))
        return 0
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    code, msg = gate(argv[1], argv[2] if len(argv) > 2 else "", argv[3] if len(argv) > 3 else "")
    if msg:
        print(msg, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
