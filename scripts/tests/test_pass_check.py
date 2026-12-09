"""pass_check.py by failure mode (R-WALK-17): a PASS comment reached the merge queue without naming the reviewed head,
without evidence per criterion, without a red the reviewer ran, or without a walk on an access or screen change.
`gh pr view` is faked by feeding its JSON through --json."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HEAD = "457e4cfbc11b837a8f9357906614df7cc236e60c"
BODY = "Acceptance criteria\n1. a\n2. b\n3. c\n4. d\n"
# The shape of pm's PASS on PR 554: a head line, a "Criteria" section with one bullet each, a red: line.
GOOD = (
    "PASS on 457e4cfbc, once CI is green at this head.\n"
    "\n"
    "Criteria, each with its evidence:\n"
    "- A rerun counts only what the pull request adds. Ran `pick` on merge 35a3f738e: 3 own, new start 0.\n"
    "- A merge group, push or local run is unchanged. By reading the code: the else branch is the old merge-base.\n"
    "- HEAD^2 exists in CI. Every checkout in ci.yml has `fetch-depth: 0`, and `bash -n` passes.\n"
    "- The trusted gate files keep the base branch. Read in the diff, and they are untouched.\n"
    "\n"
    "red: the reviewer saw the old start count 3 use cases as the pull request's own and the new start count 0.\n"
    "\n"
    "Not run: a live rerun on GitHub. No screen or guard change, so no walk.\n"
)


def check(tmp: Path, comment: str, files: list[str] | None = None, head: str = HEAD) -> tuple[int, str]:
    data = {
        "headRefOid": head,
        "body": BODY,
        "files": [{"path": p} for p in (files or ["services/a/src/x.py"])],
        "comments": [{"body": "looks fine"}, {"body": comment}, {"body": "queued"}],
    }
    path = tmp / "pr.json"
    path.write_text(json.dumps(data))
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/pass_check.py"), "--pr", "1", "--json", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


def test_good_pass_is_accepted(tmp_path: Path) -> None:
    code, out = check(tmp_path, GOOD)
    assert code == 0, out


def test_pass_on_an_older_head_says_which_commits_to_re_review(tmp_path: Path) -> None:
    code, out = check(tmp_path, GOOD.replace("457e4cfbc", "8dc56f115"))
    assert code == 1 and "re-review commits since 8dc56f115" in out, out


def test_pass_that_names_no_head_is_refused(tmp_path: Path) -> None:
    code, out = check(tmp_path, "PASS, looks right.\n" + GOOD.split("\n", 1)[1])
    assert code == 1 and "names no head" in out, out


def test_missing_criterion_line_is_named(tmp_path: Path) -> None:
    lines = [line for line in GOOD.split("\n") if "HEAD^2 exists" not in line]
    code, out = check(tmp_path, "\n".join(lines))
    assert code == 1 and "found 3 of 4" in out, out


def test_pass_without_a_red_line_is_refused(tmp_path: Path) -> None:
    code, out = check(tmp_path, GOOD.replace("red:", "green:"))
    assert code == 1 and "red:" in out, out


def test_walk_line_is_required_for_a_console_or_policy_change(tmp_path: Path) -> None:
    for path in ("apps/console/src/app/page.tsx", "packages/ops_policy/src/ops_policy/gate.py"):
        code, out = check(tmp_path, GOOD, files=[path])
        assert code == 1 and "walk:" in out, out
    code, out = check(tmp_path, GOOD + "walk: admin and member at 457e4cfbc, no errors\n", files=["apps/console/a.tsx"])
    assert code == 0, out
