#!/usr/bin/env python3
"""A branch is pushed only when its card has an approved plan and an architecture review, read from cl.

  push_gate.py <branch> [<local-branch> [<head sha>]]     exit 0 allow, 1 refuse (one line naming the fix)
  push_gate.py card <branch>                 print the card id the branch is linked to

Called by .githooks/pre-push for every branch that is not main, develop, release/*, hotfix/* or dependabot/*. The
link from branch to card is `git config branch.<branch>.card <id>` in the clone (scripts/lane.sh --card writes it), so
no card id appears in a branch name, a pull request or a commit. cl's own state decides:
- plan approved: `plan.approvedBy` is set, or the plan touches no shared part (`gated` empty) and is not waiting for the
  owner: cl's own claim rule;
- architecture review, before the build: a note (`cl note`) on the card from an agent named design-reviewer or
  design-reviewer-<card> (the cl-design-reviewer agent records the acceptance criteria that way), or a `review-approve`
  event. A later `review-changes` verdict refuses. The writer of the plan, or the pusher, never counts as the reviewer.
- plan approver: `plan.approvedBy` is not the plan's own author and not the identity that pushes.
Notes and events carry an agent id only; the id-to-name map is the board's `agents` list (one 8.6MB read, made only
when a note or an approver has to be named).
A branch with an open pull request created before GATE_FROM is exempt (OPS_GH names another gh program, tests).
A branch whose own commits (against the merge base with origin/develop) change only documents, or that only merges
origin/develop, needs no card; agent guides, skills, workflow prompts, use-case pages and CLAUDE.md keep the gate.
Housekeeping, a diff inside .github/, scripts/, make/, Makefile and docs/ only, needs no card either, except the gate's
own files, hooks, workflows, owner list, agent guides and use-case pages (LOCKED).
With a card, a diff under SMALL_LINES changed lines that touches no console route or page, OpenAPI document, migration
or access package skips the plan and design-review checks; a diff over MAX_LINES is refused unless a card note starts
`size-ok:`. Lines exclude generated files and test fixtures.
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
    "push_gate: branch {b} has no card link; run `scripts/lane.sh --set-card {b} <card id>` "
    "(or create the lane with scripts/lane.sh --card <card id> <lane> {b}), then push again"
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
    """A copy of cl's claim rule (workflow.ts, `stories.plan`): `approvedBy` is set, or the plan touches no shared part
    and is not waiting for the owner, which cl records as claimable with the owner reviewing the result. cl has no
    read-only answer to "is this card claimable" (a claim would take the card), and story read carries only
    `plan.gated`, `approvedBy` and `wait`, so the rule is repeated here."""
    plan = story.get("plan") or {}
    if plan.get("approvedBy"):
        return True
    return bool(plan) and plan.get("gated") == [] and story.get("wait") != "plan"


DESIGN_REVIEWER = re.compile(r"^(ops-)?design-reviewer(-|$)")


def cl_json(*args: str) -> dict[str, Any]:
    cl = os.environ.get("OPS_CL", "cl")
    try:
        done = subprocess.run(
            [cl, "--project", PROJECT, *args, "--json"], capture_output=True, text=True, timeout=120, check=False
        )
        data = json.loads(done.stdout)["data"] if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        data = None
    return data if isinstance(data, dict) else {}


def base_name(name: Any) -> str:
    """cl shows an agent as `name (abc123)` when the name is shared; the part before the bracket is the name."""
    return str(name or "").split(" (")[0]


class Names:
    """Agent id to name, read from the board once, only when asked."""

    def __init__(self) -> None:
        self._map: dict[str, str] | None = None

    def of(self, ident: str) -> str:
        if self._map is None:
            board = cl_json("board")
            self._map = {a["id"]: base_name(a.get("name")) for a in board.get("agents") or [] if a.get("id")}
        return self._map.get(ident, "")

    def ids_named(self, name: str) -> set[str]:
        self.of("")
        return {i for i, n in (self._map or {}).items() if name and n == name}


def pusher_ids(names: Names) -> set[str]:
    """Ids of the identity this clone acts as (`cl whoami`), which is the one that pushes."""
    return names.ids_named(base_name(cl_json("whoami").get("name")))


def authors_of_plan(story: dict[str, Any]) -> set[str]:
    return {e["actor"] for e in story.get("events") or [] if e.get("action") == "plan" and e.get("actor")}


def problems(story: dict[str, Any], names: Names | None = None, pushers: set[str] | None = None) -> list[str]:
    names = names or Names()
    out = []
    events = story.get("events") or []
    approver = (story.get("plan") or {}).get("approvedBy")
    if not plan_approved(story):
        out.append("the plan is not approved (the owner or orchestrator approves it in cl)")
    elif approver and (story.get("plan") or {}).get("gated"):
        # cl stamps approvedBy with the author on a plan that touches no shared part, so only a plan that waited for the
        # owner can be approved by the wrong identity.
        mine = authors_of_plan(story) | (pushers if pushers is not None else pusher_ids(names))
        if approver in mine:
            out.append(
                "the plan was approved by the identity that wrote or pushes it (the owner or orchestrator approves)"
            )
    verdicts = [e.get("action") for e in events if e.get("action") in ("review-approve", "review-changes")]
    if verdicts and verdicts[-1] == "review-changes":
        out.append(
            "the last architecture review asked for changes "
            "(answer them, then a reviewer runs `cl review <id> approve`)"
        )
    elif not verdicts:
        builders = authors_of_plan(story) | (pushers if pushers is not None else pusher_ids(names))
        reviewed = any(
            e.get("action") in ("comment", "note")
            and e.get("actor") not in builders
            and DESIGN_REVIEWER.match(names.of(e.get("actor") or ""))
            for e in events
        )
        if not reviewed:
            out.append(
                "no architecture review is recorded (run the cl-design-reviewer agent: it notes the acceptance "
                "criteria on the card as design-reviewer-<card>; or a separate reviewer runs `cl review <id> approve`)"
            )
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


HOUSEKEEPING = re.compile(r"^(\.github/|scripts/|make/|Makefile$|docs/)")
# Rule files and guides keep the full gate inside the housekeeping folders: the gate, the hooks, the workflows, the
# owner list, agent guides and use-case pages.
LOCKED = re.compile(
    r"^\.githooks/|^\.github/(workflows|rulesets|prompts)/|^\.github/CODEOWNERS$"
    r"|^scripts/(ci_ok|push_gate|box_gate|local_verify)\.py$|^[.]claude/(agents|skills)/|(^|/)(CLAUDE|AGENTS)\.md$"
    r"|^docs/usecases/"
)
# Not counted: lockfiles, the committed OpenAPI documents and the SDKs' generated layer (`make openapi`), test fixtures
# and changelog entries, each at the place the repository keeps them.
UNCOUNTED = re.compile(
    r"(^|/)(pnpm-lock\.yaml|uv\.lock)$|^services/[^/]+/openapi\.json$"
    r"|^sdk/python/src/ops_ai/_generated/|^sdk/typescript/src/generated/"
    r"|(^|/)tests/fixtures/|^examples/.+/fixtures/|^changelog/"
)
# Paths where a small change still needs a plan: a console route or page, an OpenAPI document, a migration, access.
SENSITIVE = re.compile(
    r"^apps/console/src/app/.*(page|route|layout)\.tsx?$|(^|/)openapi\.json$|(^|/)migrations/|^packages/ops_access/"
)
SMALL_LINES = 100
MAX_LINES = 400
EXIT_TOO_BIG = "push_gate: {n} changed lines; the limit is {m}. Split it, or add the line size-ok: <reason> to the card"


def housekeeping_only(files: list[str]) -> bool:
    return bool(files) and all(HOUSEKEEPING.match(f) and not LOCKED.search(f) for f in files)


def changed_lines(head: str) -> int | None:
    """Added plus deleted lines of the head against its merge base with origin/develop, without the uncounted files;
    None when the base or the head is unknown (the size rules then do not apply)."""
    base = subprocess.run(["git", "merge-base", head, "origin/develop"], capture_output=True, text=True, check=False)
    if base.returncode or not base.stdout.strip():
        return None
    done = subprocess.run(
        ["git", "diff", "--numstat", "--no-renames", base.stdout.strip(), head],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        return None
    total = 0
    for row in done.stdout.splitlines():
        added, deleted, name = row.split("\t", 2)
        if not UNCOUNTED.search(name) and added != "-":  # a binary file shows "-"
            total += int(added) + int(deleted)
    return total


def size_ok(story: dict[str, Any], pushers: set[str]) -> bool:
    """A `size-ok:` note from anyone but the pusher's own agent: the builder cannot lift its own cap."""
    return any(
        e.get("action") in ("comment", "note")
        and e.get("actor") not in pushers
        and re.match(r"\s*size-ok:", e.get("note") or "")
        for e in story.get("events") or []
    )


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


# Pull requests opened before this instant were built before the gate existed, so they are exempt; a branch with no
# pull request yet, or one opened later, is gated. Set to the merge time of the gate.
GATE_FROM = "2026-12-06T00:00:00Z"


def opened_before_gate(branch: str) -> bool:
    """True when an open pull request for the branch was created before GATE_FROM, as gh reports it. gh unreachable or
    unreadable means not exempt: the gate never guesses."""
    gh = os.environ.get("OPS_GH", "gh")
    try:
        done = subprocess.run(
            [gh, "pr", "list", "--head", branch, "--state", "open", "--json", "createdAt"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        made = [str(p["createdAt"]) for p in json.loads(done.stdout)] if done.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return False
    return bool(made) and all(m < GATE_FROM for m in made)  # ISO 8601 UTC strings order as text


def gate(remote_branch: str, local_branch: str = "", head: str = "") -> tuple[int, str]:
    # A docs-only branch and a branch that only merges develop change no behaviour: no plan to approve.
    files = own_changes(head) if head else None
    if files is not None and docs_only(files):
        return 0, ""
    if files is not None and housekeeping_only(files):
        log_decision(remote_branch, "", "housekeeping")
        return 0, "housekeeping: no card needed"
    if opened_before_gate(remote_branch):
        log_decision(remote_branch, "", "pre-gate-pr")
        return 0, ""
    card = card_for(local_branch, remote_branch)
    if not card:
        log_decision(remote_branch, "", "no-card")
        return 1, EXIT_NO_CARD.format(b=remote_branch)
    # The card must exist and be readable even for a small fix: only the plan and review checks are skipped.
    try:
        story = cl_story(card)
    except RuntimeError as e:
        log_decision(remote_branch, card, "cl-down")
        return 1, f"push_gate: refused, {e}; check that cl is running and card {card} exists, then push again"
    lines = changed_lines(head) if head and files is not None else None
    if lines is not None and lines < SMALL_LINES and not any(SENSITIVE.search(f) for f in files or []):
        log_decision(remote_branch, card, "small-fix")
        return 0, ""
    if lines is not None and lines > MAX_LINES:
        pushers = (
            pusher_ids(Names())
            if any(e.get("action") in ("comment", "note") for e in story.get("events") or [])
            else set()
        )
        if not size_ok(story, pushers):
            log_decision(remote_branch, card, "too-big")
            return 1, EXIT_TOO_BIG.format(n=lines, m=MAX_LINES)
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
