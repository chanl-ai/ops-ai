#!/usr/bin/env python3
"""What cl says about a branch's card, printed before the push. cl is a helper, never a blocker (decided 2026-12-21): a
card without an approved plan or an architecture review, no card link, a closed card and a cl that cannot be reached or
read each print a `warning:` line, and the push goes ahead. The gates that hold a change are the pull request's review,
QA, CI and the merge queue. The one refusal left is a stale origin/develop, because nothing was compared then.

  push_gate.py [--no-card] <branch> [<local-branch> [<head sha>]]     exit 0 push (cl problems warn), 1 refuse
  push_gate.py card <branch>                 print the card id the branch is linked to
  push_gate.py exempt <branch>               exit 0 when the branch is never gated (hotfix/*, dependabot/*), else 1

Called by .githooks/pre-push for every branch that is not main, develop, rc/*, release/* or hotfix/*. hotfix/* and
dependabot/* are exempt here too, whoever calls: no card, plan or review, even with a rule file in the diff (decided
2026-12-11). `--no-card` is for any other dependency branch: no card, but rule files keep the check. The
link from branch to card is `git config branch.<branch>.card <id>` in the clone (scripts/lane.sh --card writes it), so
no card id appears in a branch name, a pull request or a commit. cl's own state is read, and each miss warns:
- plan approved: `plan.approvedBy` is set, or the plan touches no shared part (`gated` empty) and is not waiting for the
  owner: cl's own claim rule;
- architecture review, before the build: a note (`cl note`) on the card from an agent named design-reviewer or
  design-reviewer-<card>, with an `ops-` or `cl-` prefix allowed (the ops-design-reviewer and cl-design-reviewer agents
  record the acceptance criteria that way), or a `review-approve` event. A later `review-changes` verdict from a
  design-reviewer warns; one from a code reviewer does not (it is the review of the built branch). The writer of the
  plan, or the pusher, never counts as the reviewer.
- plan approver: `plan.approvedBy` is not the plan's own author and not the identity that pushes.
Notes and events carry an agent id only; the id-to-name map is the board's `members` and `agents` lists (one 8.6MB read,
made only when a note or an approver has to be named). A `review-changes` whose actor has no name counts as a design
review's: the gate does not drop a verdict it cannot place.
A branch with an open pull request created before GATE_FROM is exempt (OPS_GH names another gh program, tests only).
A branch whose own commits (against the merge base with origin/develop) change only documents, or that only merges
origin/develop, needs no card; agent guides, skills, workflow prompts, use-case pages and CLAUDE.md keep the check.
Housekeeping, a diff inside .github/, scripts/, make/, Makefile and docs/ only, needs no card either, except the gate's
own files, hooks, workflows, shared build steps, owner list, agent guides and use-case pages (LOCKED).
With a card, a diff under SMALL_LINES changed lines that touches no console route or page, OpenAPI document, migration
or access package skips the plan and design-review checks; a diff over LARGE_LINES only prints a warning. Lines
exclude generated files and test fixtures.
cl unreachable or unreadable warns that the card was not checked: the gate never guesses, and never stops the push for
it. Every decision is logged (log_decision), and a warned push is never logged as "allowed". OPS_CL names another cl
program (tests only, with PUSH_GATE_TEST=1).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Literal

PROJECT = "ops-ai"


def stand_in(name: str, default: str) -> str:
    """OPS_CL, OPS_GH and OPS_GATE_LOG name test stand-ins; a real push ignores them (tests set PUSH_GATE_TEST=1)."""
    return os.environ.get(name, default) if os.environ.get("PUSH_GATE_TEST") == "1" else default


NO_CARD_WARNING = (
    "branch {b} has no card link, so its plan and review were not checked; "
    "run `scripts/lane.sh --set-card {b} <card id>` "
    "(or create the lane with scripts/lane.sh --card <card id> <lane> {b})"
)


def warning(text: str) -> str:
    """One line for the pusher. The push goes ahead: cl's answer is shown, never enforced."""
    return f"warning: push_gate: {text}"


def cl_story(card: str) -> dict[str, Any]:
    cl = stand_in("OPS_CL", "cl")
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
    except ValueError as e:  # output that is not UTF-8 fails in the decode of `text=True`
        raise RuntimeError("cl answered something unreadable") from e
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


DESIGN_REVIEWER = re.compile(r"^((ops|cl)-)?design-reviewer(-|$)")


def cl_json(*args: str) -> dict[str, Any]:
    cl = stand_in("OPS_CL", "cl")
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
    """Agent id to name, read from the board once, only when asked. The board's `members` list holds every agent and
    person; its `agents` list holds the agents with work on the board and carries the `name (abc123)` form, so it is
    read last and wins. An id on neither list has no name."""

    def __init__(self) -> None:
        self._map: dict[str, str] | None = None
        self.failed = False

    def of(self, ident: str) -> str:
        if self._map is None:
            board = cl_json("board")
            self.failed = not board
            people = [*(board.get("members") or []), *(board.get("agents") or [])]
            self._map = {p["id"]: base_name(p.get("name")) for p in people if p.get("id")}
        return self._map.get(ident, "")

    def ids_named(self, name: str) -> set[str]:
        self.of("")
        return {i for i, n in (self._map or {}).items() if name and n == name}


def pusher_ids(names: Names) -> set[str] | None:
    """Ids of the identity this clone acts as (`cl whoami`), which is the one that pushes. None when whoami or the board
    cannot be read: nothing that depends on who pushes then counts."""
    who = cl_json("whoami")
    ids = names.ids_named(base_name(who.get("name")))
    return None if not who or names.failed else ids


def authors_of_plan(story: dict[str, Any]) -> set[str]:
    return {e["actor"] for e in story.get("events") or [] if e.get("action") == "plan" and e.get("actor")}


# pushers: False asks cl who is pushing; a set of ids, or None for "could not be read", is the answer already known.
def problems(
    story: dict[str, Any], names: Names | None = None, pushers: Literal[False] | set[str] | None = False
) -> list[str]:
    names = names or Names()
    out = []
    events = story.get("events") or []
    who = pusher_ids(names) if pushers is False else pushers
    known = who is not None
    builders = authors_of_plan(story) | (who or set())
    approver = (story.get("plan") or {}).get("approvedBy")
    if not known:
        out.append("cannot tell who is pushing (cl whoami or the board did not answer), so no review counts")
    if not plan_approved(story):
        out.append("the plan is not approved (the owner or orchestrator approves it in cl)")
    elif approver and (story.get("plan") or {}).get("gated") and (not known or approver in builders):
        # cl stamps approvedBy with the author on a plan that touches no shared part, so only a plan that waited for the
        # owner can be approved by the wrong identity.
        out.append("the plan was approved by the identity that wrote or pushes it (the owner or orchestrator approves)")
    # cl writes review-changes only after a hand-back, for the evidence review of the built branch (a design review
    # before the build is a note), and the event carries only the actor. A review-changes counts as an architecture
    # review when its actor is named design-reviewer; a code reviewer's verdict must not stop the push of its own fix.
    # When the board cannot be read, or does not list the actor, the actor cannot be told, so its review-changes counts.

    def design_changes(e: dict[str, Any]) -> bool:
        name = names.of(e.get("actor") or "")
        return names.failed or not name or bool(DESIGN_REVIEWER.match(name))

    verdicts = [
        e.get("action")
        for e in events
        if e.get("action") == "review-approve" or (e.get("action") == "review-changes" and design_changes(e))
    ]
    if verdicts and verdicts[-1] == "review-changes":
        out.append(
            "the last architecture review asked for changes "
            "(answer them, then a reviewer runs `cl review <id> approve`)"
        )
    else:
        approved = known and any(e.get("action") == "review-approve" and e.get("actor") not in builders for e in events)
        reviewed = known and any(
            e.get("action") in ("comment", "note")
            and e.get("actor") not in builders
            and DESIGN_REVIEWER.match(names.of(e.get("actor") or ""))
            for e in events
        )
        if not approved and not reviewed:
            out.append(
                "no architecture review is recorded from another agent (run the cl-design-reviewer agent: it notes the "
                "acceptance criteria on the card as design-reviewer-<card>; or a separate reviewer runs "
                "`cl review <id> approve`)"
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
    """One line per decision in the user's state folder; the flow score counts a merged pull request whose first
    logged decision was not "allowed", so a warned push (outcome warned, no-card, cl-down or closed) is never
    "allowed"."""
    path = Path(stand_in("OPS_GATE_LOG", str(Path.home() / ".local/state/ops-ai/push-gate.log")))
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
# Rule files and guides keep the full gate everywhere: the gate, the hooks and the scripts they call, the merge queue's
# review check, the workflows and the build steps they share, the owner list, agent guides and use-case pages. The
# gate's own scripts (push_gate, box_gate, local_verify, pr_flow, walk_log) are also in .github/CODEOWNERS and strong in
# config/review-levels.txt.
LOCKED = re.compile(
    r"^\.githooks/|^\.github/(actions|workflows|rulesets|prompts)/|^\.github/CODEOWNERS$"
    r"|^scripts/(ci_ok|push_gate|box_gate|local_verify|pr_flow|walk_log|git-rules|agent-guard)\.py$"
    r"|^scripts/(changelog-check|commit-message-check|qa-fix-check)\.mjs$|^scripts/(verify-staged|install-hooks)\.sh$"
    r"|^[.]claude/|(^|/)(CLAUDE|AGENTS)\.md$|^docs/usecases/"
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
LARGE_LINES = 400
WARN_BIG = (
    "{n} changed lines: large; split it if the work allows, otherwise say in the pull request why it is one piece"
)
CLOSED = ("done", "dropped", "shipped")


def is_locked(files: list[str]) -> bool:
    return any(LOCKED.search(f) for f in files)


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
# pull request yet, or one opened later, is gated. Must not be earlier than the merge time of the gate.
GATE_FROM = "2026-12-06T12:00:00Z"


def opened_before_gate(branch: str) -> bool:
    """True when an open pull request for the branch was created before GATE_FROM, as gh reports it. gh unreachable or
    unreadable means not exempt: the gate never guesses."""
    gh = stand_in("OPS_GH", "gh")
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


def stale(head: str) -> bool:
    """The local origin/develop is the pushed head: the diff is empty because the ref is stale."""
    sha = subprocess.run(["git", "rev-parse", "origin/develop"], capture_output=True, text=True, check=False)
    return sha.returncode == 0 and sha.stdout.strip() == head


# Never gated: a same-day hotfix and the branches the dependency bot opens (decided 2026-12-11). Exact prefixes only,
# so a name that merely contains one is gated like any lane branch.
EXEMPT_PREFIXES = ("hotfix/", "dependabot/")


def exempt(branch: str) -> bool:
    return branch.startswith(EXEMPT_PREFIXES)


def gate(remote_branch: str, local_branch: str = "", head: str = "", no_card: bool = False) -> tuple[int, str]:
    if exempt(remote_branch):
        log_decision(remote_branch, "", "exempt-branch")
        return 0, ""
    files = own_changes(head) if head else None
    if files == [] and stale(head):
        return 1, "push_gate: origin/develop is stale; run git fetch, then push again"
    locked = files is not None and is_locked(files)
    lines = changed_lines(head) if head and files is not None else None
    big = WARN_BIG.format(n=lines) if lines is not None and lines > LARGE_LINES else ""

    def said(*notes: str) -> str:
        return "\n".join(m for m in (*notes, big) if m)

    # No card needed: documents, a plain develop merge, housekeeping, a dependency branch; never a rule file.
    if files is not None and not locked:
        free = (
            "" if docs_only(files) or no_card else "housekeeping: no card needed" if housekeeping_only(files) else None
        )
        if free is not None:
            if free:
                log_decision(remote_branch, "", "housekeeping")
            return 0, said(free)
    if opened_before_gate(remote_branch):
        log_decision(remote_branch, "", "pre-gate-pr")
        return 0, said()
    card = card_for(local_branch, remote_branch)
    if not card:
        log_decision(remote_branch, "", "no-card")
        return 0, said(warning(NO_CARD_WARNING.format(b=remote_branch)))
    # The card must exist, be readable and be open even for a small fix: only the plan and review checks are skipped.
    # What cl cannot answer is a warning too: the card was not checked, and the push goes ahead.
    try:
        story = cl_story(card)
    except RuntimeError as e:
        log_decision(remote_branch, card, "cl-down")
        return 0, said(
            warning(f"card {card} for {remote_branch} was not checked: {e}; check that cl runs and the card exists")
        )
    if story.get("bucket") in CLOSED:
        log_decision(remote_branch, card, "closed")
        return 0, said(warning(f"card {card} is {story.get('bucket')}; link the branch to an open card"))
    if lines is not None and not locked and lines < SMALL_LINES and not any(SENSITIVE.search(f) for f in files or []):
        log_decision(remote_branch, card, "small-fix")
        return 0, said()
    try:
        found = problems(story)
    except (AttributeError, KeyError, TypeError, ValueError) as e:  # a card of a shape the gate does not know
        log_decision(remote_branch, card, "cl-down")
        return 0, said(
            warning(f"card {card} for {remote_branch} was not checked: cl's answer is unreadable ({type(e).__name__})")
        )
    if found:
        log_decision(remote_branch, card, "warned")
        return 0, said(*(warning(f"card {card} for {remote_branch}: {p}") for p in found))
    log_decision(remote_branch, card, "allowed")
    return 0, said()


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[1] == "card":
        print(card_for(argv[2]))
        return 0
    if len(argv) >= 3 and argv[1] == "exempt":
        return 0 if exempt(argv[2]) else 1
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    no_card = argv[1] == "--no-card"  # a dependency branch not named dependabot/: no card, but rule files keep the gate
    args = argv[2:] if no_card else argv[1:]
    code, msg = gate(args[0], args[1] if len(args) > 1 else "", args[2] if len(args) > 2 else "", no_card)
    if msg:
        print(msg, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
