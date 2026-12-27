#!/usr/bin/env python3
"""What a product change does to the pages a reader sees, by two rules.

  1. A feat or fix commit edits no reader page. The page change goes in its own docs commit, which the pull request's
     docs review reads (scripts/pr_flow.py); a changelog fragment is not a reader page and stays with the commit.
  2. A pull request that retires or renames a policy (ops_access POLICIES: its key or its title, or a note that now
     starts "Retired") leaves no reader page naming the old key or title, since the page would send a reader to a
     setting that is gone.

Reader pages are the pages of the docs site's reader tabs (`apps/docs/scripts/check-public-pages.mjs --list`). The base
is what scripts/ci-own-base.sh prints for $BASE_SHA (origin/develop when unset), as for the other `checks` entries; with
no base that can be found the check says so and passes, except on GitHub Actions, where it fails.

  check_docs_impact.py [--base REF]
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLICIES_FILE = "packages/ops_access/src/ops_access/policies.py"
PRODUCT_COMMIT = re.compile(r"^(?:feat|fix)(?:\([^)]*\))?!?:")
# Rule 1 reads commits written from this date on; open pull requests hold older feat or fix commits that edit a page.
SINCE = datetime(2026, 12, 23, tzinfo=UTC)


def page_edits_in_product_commits(
    commits: list[tuple[str, str, list[str]]], is_reader: Callable[[str], bool]
) -> list[str]:
    """One problem per feat or fix commit (sha, subject, paths) that edits a reader page."""
    out = []
    for sha, subject, paths in commits:
        pages = [p for p in paths if is_reader(p)]
        if PRODUCT_COMMIT.match(subject) and pages:
            more = f" and {len(pages) - 1} more" if len(pages) > 1 else ""
            out.append(
                f"{sha[:9]} ({subject[:60]}) edits {pages[0]}{more}; put the page change in its own docs commit, "
                "which the docs review reads"
            )
    return out


def policy_facts(source: str) -> dict[str, tuple[str, bool]]:
    """Each policy of POLICIES in `source`: key -> (title, whether its note starts "Retired")."""
    found: dict[str, tuple[str, bool]] = {}
    for node in ast.walk(ast.parse(source)):
        target = node.targets[0] if isinstance(node, ast.Assign) else getattr(node, "target", None)
        if not (isinstance(target, ast.Name) and target.id == "POLICIES" and isinstance(node.value, ast.Tuple)):  # type: ignore[attr-defined]
            continue
        for call in node.value.elts:  # type: ignore[attr-defined]
            if not (isinstance(call, ast.Call) and call.args and isinstance(call.args[0], ast.Constant)):
                continue
            note = call.args[2].value if len(call.args) > 2 and isinstance(call.args[2], ast.Constant) else ""
            title = next(
                (k.value.value for k in call.keywords if k.arg == "title" and isinstance(k.value, ast.Constant)), ""
            )
            found[str(call.args[0].value)] = (str(title), str(note).startswith("Retired"))
    return found


def policy_names_still_on_pages(before: str, after: str, pages: dict[str, str]) -> list[str]:
    """One problem per reader page that names a policy key or title the change retired, renamed or removed."""
    old, new = policy_facts(before), policy_facts(after)
    titles_now = {title for title, _ in new.values()}
    gone: list[tuple[str, str]] = []
    for key, (title, _) in old.items():
        if key not in new or (new[key][1] and not old[key][1]):
            gone += [("key", key), ("title", title)]
        elif title and title != new[key][0]:
            gone.append(("title", title))
    problems = []
    for path, text in pages.items():
        for kind, name in dict.fromkeys(gone):
            if (
                name
                and (kind == "key" or name not in titles_now)
                and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text)
            ):
                problems.append(f"{path} still names the {kind} {name!r} of a policy this change retired or renamed")
    return problems


def run(*cmd: str, cwd: Path = ROOT) -> str:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True).stdout


def own_base(requested: str | None) -> str | None:
    start = requested or os.environ.get("BASE_SHA") or "origin/develop"
    try:
        return run("bash", str(ROOT / "scripts/ci-own-base.sh"), start).strip() or None
    except (subprocess.CalledProcessError, OSError):
        return None


def commits_since(base: str) -> list[tuple[str, str, list[str]]]:
    """The change's own commits written on or after SINCE (author date, which a rebase keeps). Commits made before the
    rule are exempt: history is never rewritten, and a pull request open when the rule arrived holds some."""
    out = []
    for line in run("git", "log", "--no-merges", "--format=%H%x1f%aI%x1f%s", f"{base}..HEAD").splitlines():
        sha, written, subject = line.split("\x1f", 2)
        if datetime.fromisoformat(written) < SINCE:
            continue
        names = run("git", "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", sha).split("\0")
        out.append((sha, subject, [n for n in names if n]))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", help="the commit the change starts from (default: ci-own-base.sh of $BASE_SHA)")
    args = parser.parse_args(argv)
    base = own_base(args.base)
    stop = 1 if os.environ.get("GITHUB_ACTIONS") else 0
    if base is None:
        print("check_docs_impact: no base commit can be found (a clone without origin/develop); not checked")
        return stop
    try:
        listed = run("node", "scripts/check-public-pages.mjs", "--list", cwd=ROOT / "apps/docs").split()
    except (subprocess.CalledProcessError, OSError) as err:
        print(f"check_docs_impact: the reader pages cannot be listed (are the docs app's packages installed?): {err}")
        return stop
    readers = set(listed)
    problems = page_edits_in_product_commits(commits_since(base), readers.__contains__)
    try:
        before = run("git", "show", f"{base}:{POLICIES_FILE}")
    except subprocess.CalledProcessError:
        before = ""
    after = (ROOT / POLICIES_FILE).read_text()
    if before and before != after:
        pages = {p: (ROOT / p).read_text() for p in sorted(readers) if (ROOT / p).is_file()}
        problems += policy_names_still_on_pages(before, after, pages)
    for problem in problems:
        print(f"check_docs_impact: {problem}", file=sys.stderr)
    if not problems:
        print(
            f"check_docs_impact: {len(readers)} reader pages; no product commit edits one, no retired policy is named"
        )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
