#!/usr/bin/env python3
"""The one store of walk lines, and the pre-push gate that reads it.

A lane branch is pushed, or marked ready, only after a local walk of that exact commit is logged. The store is
<git common dir>/walks.log: shared by every lane tree and the main checkout (like lanes.tsv), never
committed. Four kinds of line, in time order:

  walk <sha9> clean|dirty pass|fail <journey>     written by `make walk-log`, by the builder's lane-walker and by pm
  ci-local <sha9> pass|fail                       written by `make ci-local` after a full run of a clean tree
  push <branch> <sha9>                            written by the pre-push hook for each push it let through
  skip <branch> <sha9> <reason>                   written for each WALK_SKIP override

  walk_log.py log --sha S --result pass|fail --journey J [--tree DIR]   append a walk line
  walk_log.py has --sha S [--tree DIR]                                  exit 0 when S has a clean pass line
  walk_log.py ci-log --sha S --rc N [--partial] [--base R] [--tree DIR] append a ci-local line (not if partial/dirty)
  walk_log.py ci-has --sha S [--tree DIR]                               exit 0 when S's newest ci-local line is a pass
  walk_log.py gate --ref R --sha S [--since X] [--tree DIR]             the pre-push check; exit 1 refuses
  walk_log.py record --ref R --sha S [--tree DIR]                       count one allowed push
  walk_log.py ship --sha S --branch B [--tree DIR]                      pr-ship check (paths on stdin if S is not local)
  walk_log.py --self-test

The newest walk line of a sha decides: a later fail or dirty line undoes an earlier pass.

A head with no clean walk of its own needs none when an earlier commit of the branch (an ancestor that origin/develop
does not hold) has a clean pass and the two trees differ only in documentation or under changelog/; a rename or a
deletion counts by the old name. Documentation is docs/ (the use case scripts included), and a .md that is a
README.md, CLAUDE.md, TRAPS.md, CHANGELOG.md or CONTRIBUTING.md, or sits at the repo root, in the .claude folder or
under changelog/. Any other .md is content the product may load, so it needs a walk. No commit after the walked one,
the head included,
may have a failed walk that no later clean pass undid. Such a push is not held to the third-push limit, and its push
line ends `leaned-on <sha9>`. A develop merge that brings any other file in therefore needs a walk, unless it passes
as a merge of commits the gate already judged.

Not gated: main, develop,
rc/*, release/*, dependabot/*, tags and deletes. hotfix/* is gated like any lane branch. Exempt: a diff against the
develop merge base that touches only .github/ and documentation (a rename counts by its source path too); a diff git
cannot read is not exempt. This file owns that rule; pr-ship calls `ship`.
The one override is WALK_SKIP="<reason>" make push: the catch line goes to pm's log
first (LANE_PLATFORM or git config ops.planning names the planning checkout) and the push is refused when it cannot
be written and read back. A push is counted before it reaches the remote, so a failed network push spends a slot.

No gate reads the ci-local line any more: `make queue` and `make requeue` queue a head on a green ci-ok and a review
PASS on it. The line stays as a record, and `ci-has` as a local tool to read it. `make ci-local` writes the line only
for a full run (no JOB, RERUN, SHARDS or PLAN, and a BASE that reaches back to develop's merge base) of the commit
that was HEAD when the run started, with no change and no untracked file at the end. The log is per clone: another
clone or machine has its own.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import itertools
import os
import subprocess
import sys
import tempfile
from pathlib import Path

MAX_PUSHES = 2  # the third push since the last walk is refused
DOC_NAMES = ("README.md", "CLAUDE.md", "TRAPS.md", "CHANGELOG.md", "CONTRIBUTING.md")


def git(tree: str, *args: str) -> str:
    done = subprocess.run(["git", "-C", tree, *args], capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else ""


def store(tree: str) -> Path:
    common = git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        sys.exit(f"walk-log: {tree} is not a git tree")
    return Path(common) / "walks.log"


def lines(tree: str) -> list[str]:
    path = store(tree)
    try:
        return path.read_text().splitlines() if path.exists() else []
    except (OSError, UnicodeDecodeError):
        sys.exit(f'pre-push: walks.log unreadable at {path}; fix or remove it, or use WALK_SKIP="<reason>" git push')


def append(tree: str, line: str) -> None:
    # One row per call: lines() splits on every line break str.splitlines() knows, so a journey or a WALK_SKIP reason
    # holding one could start a row of its own, such as `ci-local <sha9> pass`, which the box gate reads as a green.
    with store(tree).open("a") as f:
        f.write(" ".join(line.splitlines()) + "\n")


def walked(rows: list[str], sha9: str) -> int:
    """Index of sha9's newest walk line if it is a clean pass, else -1: a later fail or dirty line undoes a pass."""
    last = -1
    for i, row in enumerate(rows):
        if row.startswith(f"walk {sha9} "):
            last = i
    if last < 0:
        return -1
    row = rows[last]
    return last if row == f"walk {sha9} clean pass" or row.startswith(f"walk {sha9} clean pass ") else -1


def skipped(rows: list[str], sha9: str) -> bool:
    return any(row.startswith("skip ") and row.split(" ", 3)[2:3] == [sha9] for row in rows)


def documentation(path: str) -> bool:
    """docs/, and markdown that is documentation by name or place. Any other .md is content the product may load
    (seed articles, sample libraries, example documents), so it counts as code."""
    if path.startswith("docs/"):
        return True
    if not path.endswith(".md"):
        return False
    parts = path.split("/")
    return len(parts) == 1 or parts[0] in (".claude", "changelog") or parts[-1] in DOC_NAMES


def exempt(branch: str, files: list[str]) -> bool:
    """The one exempt rule: dependabot, or a diff of only .github/ and documentation."""
    if branch.startswith("dependabot/"):
        return True
    return all(f.startswith(".github/") or documentation(f) for f in files)


UNGATED = ("main", "master", "develop")
UNGATED_PREFIXES = ("rc/", "release/", "dependabot/")


def gated_ref(ref: str) -> bool:
    """Only a lane branch is gated: tags, main, develop, rc, release and dependabot refs are not. hotfix/* is gated."""
    if ref.startswith("refs/") and not ref.startswith("refs/heads/"):
        return False
    name = ref.removeprefix("refs/heads/")
    return not (name in UNGATED or name.startswith(UNGATED_PREFIXES))


def tree_changes(tree: str, old: str, new: str) -> list[str] | None:
    """The paths that differ between two commits' trees, both names of a rename; None when git cannot say."""
    cmd = ["git", "-C", tree, "diff", "--name-only", "-z", "--no-renames", "--ignore-submodules=none", old, new]
    done = subprocess.run(cmd, capture_output=True, check=False)
    if done.returncode != 0:
        return None
    return [os.fsdecode(f) for f in done.stdout.split(b"\0") if f]


def failed(rows: list[str], sha9: str) -> bool:
    """True when the commit has a failed walk that no later clean pass undid: a dirty pass does not hide it."""
    bad = False
    for parts in (row.split() for row in rows if row.startswith(f"walk {sha9} ")):
        if parts[3:4] == ["fail"]:
            bad = True
        elif parts[2:4] == ["clean", "pass"]:
            bad = False
    return bad


def walk_leaned_on(tree: str, base: str, sha: str, rows: list[str]) -> str:
    """The sha9 of the walked commit in base..sha whose walk still covers sha, else "" (the rule is in the docstring
    at the top). Every git question that cannot be answered gives "", so a walk is asked for."""
    if not base:
        return ""
    for old in git(tree, "rev-list", "--topo-order", f"{base}..{sha}").split():
        if old == sha or walked(rows, old[:9]) < 0:
            continue
        after = git(tree, "rev-list", f"{old}..{sha}").split()
        if not after or any(failed(rows, c[:9]) for c in after):
            continue
        files = tree_changes(tree, old, sha)
        if files is not None and all(f.startswith("changelog/") or documentation(f) for f in files):
            return old[:9]
    return ""


def refusal(sha9: str, branch: str, why: str) -> str:
    return (
        f"pre-push: {why}\n"
        f"  Walk this exact commit, then log it, then push once:\n"
        f'    1. make agent-ui-walk ROUTES="<changed routes>" STATES=1   (and the card\'s use cases) on {sha9}\n'
        f"    2. make walk-log SHA={sha9} RESULT=pass JOURNEY=<journey>\n"
        f"    3. make push\n"
        f'  Skipping is logged and counted: WALK_SKIP="<reason>" make push  ({branch})'
    )


def cmd_log(a: argparse.Namespace) -> int:
    tree = a.tree
    sha = git(tree, "rev-parse", a.sha)
    if not sha:
        print(f"walk-log: {a.sha} is not a commit in {tree}", file=sys.stderr)
        return 2
    head = git(tree, "rev-parse", "HEAD")
    if head != sha:
        print(f"walk-log: {tree} is at {head[:9]}, not {sha[:9]}; walk the tree at the commit you log", file=sys.stderr)
        return 2
    dirty = bool(git(tree, "status", "--porcelain", "--untracked-files=no"))
    line = f"walk {sha[:9]} {'dirty' if dirty else 'clean'} {a.result} {a.journey}"
    append(tree, line)
    print(line)
    return 0


def cmd_has(a: argparse.Namespace) -> int:
    sha9 = git(a.tree, "rev-parse", a.sha)[:9] or a.sha[:9]
    return 0 if walked(lines(a.tree), sha9) >= 0 else 1


DEVELOP = "origin/develop"


def covers_develop_diff(tree: str, base: str, sha: str) -> bool:
    """True when a run planned from `base` saw every change the commit makes against develop: the merge base it planned
    from is develop's merge base with the commit, or older. BASE=HEAD plans from the commit itself, an empty diff."""
    planned = git(tree, "merge-base", base, sha)
    develop = git(tree, "merge-base", DEVELOP, sha)
    if not planned or not develop:
        return False
    older = subprocess.run(
        ["git", "-C", tree, "merge-base", "--is-ancestor", planned, develop], capture_output=True, check=False
    )
    return older.returncode == 0


def cmd_ci_log(a: argparse.Namespace) -> int:
    tree = a.tree
    sha = git(tree, "rev-parse", a.sha)
    if not sha:
        print(f"ci-log: {a.sha} is not a commit in {tree}", file=sys.stderr)
        return 2
    if a.partial:
        print("ci-local: a partial run (JOB, PLAN, RERUN or SHARDS), not logged")
        return 0
    if not covers_develop_diff(tree, a.base, sha):
        print(
            f"ci-local: planned from {a.base}, which does not reach back to the merge base with {DEVELOP}; not logged"
        )
        return 0
    head = git(tree, "rev-parse", "HEAD")
    if head != sha:
        # The recipe reads the commit before the run; a commit made while it ran was not tested.
        print(f"ci-local: HEAD is {head[:9]}, not {sha[:9]}, where the run started; not logged")
        return 0
    # Untracked files count: a run that saw a file the commit does not hold proves nothing about the commit.
    if git(tree, "status", "--porcelain"):
        print(f"ci-local: the tree is not clean at {sha[:9]}, not logged")
        return 0
    line = f"ci-local {sha[:9]} {'pass' if a.rc == 0 else 'fail'}"
    append(tree, line)
    print(line)
    return 0


def ci_passed(rows: list[str], sha9: str) -> bool:
    """True when the newest ci-local line of sha9 is a pass: a later red run undoes an earlier green one."""
    mine = [row for row in rows if row.startswith(f"ci-local {sha9} ")]
    return bool(mine) and mine[-1] == f"ci-local {sha9} pass"


def cmd_ci_has(a: argparse.Namespace) -> int:
    sha9 = git(a.tree, "rev-parse", a.sha)[:9] or a.sha[:9]
    if ci_passed(lines(a.tree), sha9):
        return 0
    print(
        f"no ci-local pass of {sha9} is logged; run make ci-local in a clean tree at that commit "
        "(a full run, no JOB, PLAN, RERUN or SHARDS), then try again"
    )
    return 1


def pm_log(tree: str, text: str) -> bool:
    """Write one catch line to pm's log and read the receipt back: exit 0 and pm-log.py's own "logged: catch" line."""
    plat = os.environ.get("LANE_PLATFORM") or git(tree, "config", "--get", "ops.planning")
    script = Path(plat) / "scripts/pm/pm-log.py" if plat else None
    if not script or not script.exists():
        return False
    cmd = ["python3", str(script), "--product", "ops-ai", "--kind", "catch", text]
    done = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return done.returncode == 0 and "logged: catch" in done.stdout


def base_of(tree: str, sha: str, since: str) -> str:
    """The develop merge base: the exempt diff is the whole branch, never only what the remote has not seen."""
    for ref in (since, "origin/develop"):
        if not ref:
            continue
        found = git(tree, "merge-base", sha, ref) if ref == "origin/develop" else ref
        if found and git(tree, "rev-parse", "--verify", "-q", f"{found}^{{commit}}"):
            return found
    return ""


def only_brings_in_parents(tree: str, sha: str) -> bool:
    """A merge whose combined diff is empty adds no change of its own: every line matches one parent, so those
    changes were walked (or exempt) where they were made. An evil merge shows its own hunks and is not exempt."""
    if not sha or len(git(tree, "rev-list", "--parents", "-n", "1", sha).split()) < 3:
        return False
    cmd = ["git", "-C", tree, "diff-tree", "--cc", "--no-commit-id", "-r", sha]
    done = subprocess.run(cmd, capture_output=True, check=False)
    return done.returncode == 0 and not done.stdout.strip()


def parents_of(tree: str, sha: str) -> list[str]:
    return git(tree, "rev-list", "--parents", "-n", "1", sha).split()[1:]


def holds(tree: str, ref: str, sha: str) -> bool:
    """True when ref holds sha. A missing ref or any git error is False."""
    cmd = ["git", "-C", tree, "merge-base", "--is-ancestor", sha, ref]
    return subprocess.run(cmd, capture_output=True, text=True, check=False).returncode == 0


def on_remote(tree: str, sha: str, branch: str) -> bool:
    """True when origin/develop or this branch's own remote ref holds sha. Every other remote-tracking ref can hold
    unwalked code: rc/*, release/* and dependabot/* pushes are not gated, and a ref can be made by hand."""
    return holds(tree, "refs/remotes/origin/develop", sha) or holds(tree, f"refs/remotes/origin/{branch}", sha)


def covered(tree: str, sha: str, rows: list[str], branch: str) -> bool:
    """A commit the gate already judged: walked, skipped or pushed, or a merge of such commits that adds nothing."""
    sha9 = sha[:9]
    if walked(rows, sha9) >= 0 or skipped(rows, sha9) or on_remote(tree, sha, branch):
        return True
    return only_brings_in_parents(tree, sha) and all(covered(tree, p, rows, branch) for p in parents_of(tree, sha))


def merge_needs_no_walk(tree: str, sha: str, branch: str) -> bool:
    """A develop merge needs no walk of its own only when every commit it merges is covered. The branch-side parent of
    a merge made on top of unpushed, unwalked commits is still unwalked code, so the head alone is not enough."""
    if not only_brings_in_parents(tree, sha):
        return False
    rows = lines(tree)
    return all(covered(tree, p, rows, branch) for p in parents_of(tree, sha))


def cmd_gate(a: argparse.Namespace) -> int:
    if not gated_ref(a.ref):
        return 0
    branch = a.ref.removeprefix("refs/heads/")
    sha = a.sha
    sha9 = sha[:9]
    if merge_needs_no_walk(a.tree, sha, branch):
        print(f"pre-push: {sha9} is a merge that only brings in its parents' changes; no walk needed")
        return 0
    base = base_of(a.tree, sha, a.since)
    files = tree_changes(a.tree, base, sha) if base else None
    if branch.startswith("dependabot/") or (files is not None and exempt(branch, files)):
        return 0
    reason = os.environ.get("WALK_SKIP", "").strip()
    if reason:
        # The catch comes first and is read back; a skip nobody can see later is refused, not warned about.
        if not pm_log(a.tree, f"walk skipped on {branch} {sha9}: {reason}"):
            print(
                f"pre-push: WALK_SKIP refused: the catch line for pm's log could not be written and read back "
                f"(set LANE_PLATFORM or git config ops.planning). Walk {sha9} instead, then make push."
            )
            return 1
        append(a.tree, f"skip {branch} {sha9} {reason}")
        print(f"pre-push: walk skipped on {branch} {sha9}: {reason} (logged)")
        return 0
    rows = lines(a.tree)
    at = walked(rows, sha9)
    if at < 0:
        leaned = walk_leaned_on(a.tree, base, sha, rows)
        if leaned:
            print(f"pre-push: {sha9} differs from walked {leaned} only in documentation or changelog; no walk needed")
            return 0
        print(refusal(sha9, branch, f"no clean passing walk of {sha9} is logged for {branch}"))
        return 1
    pushes = sum(1 for row in rows[at + 1 :] if row.startswith(f"push {branch} "))
    if pushes >= MAX_PUSHES:
        print(
            refusal(sha9, branch, f"third push of {branch} since its last walk ({pushes} already); the walk is spent")
        )
        return 1
    return 0


def cmd_record(a: argparse.Namespace) -> int:
    if gated_ref(a.ref):
        rows = lines(a.tree)
        line = f"push {a.ref.removeprefix('refs/heads/')} {a.sha[:9]}"
        if walked(rows, a.sha[:9]) < 0 and not skipped(rows, a.sha[:9]):
            leaned = walk_leaned_on(a.tree, base_of(a.tree, a.sha, ""), a.sha, rows)
            line += f" leaned-on {leaned}" if leaned else ""
        append(a.tree, line)
    return 0


def cmd_ship(a: argparse.Namespace) -> int:
    """pr-ship's check: exit 0 when the head needs no walk or has a clean pass or a logged skip, 1 otherwise.

    The changed files come from the local diff against the develop merge base when the head commit is in this tree
    (renames count by their source path), else from stdin, one path per line (gh pr diff --name-only).
    """
    sha9 = a.sha[:9]
    full = git(a.tree, "rev-parse", "--verify", "-q", f"{a.sha}^{{commit}}")
    if merge_needs_no_walk(a.tree, full, a.branch):
        return 0
    base = base_of(a.tree, full, "") if full else ""
    files = tree_changes(a.tree, base, full) if base else [f for f in sys.stdin.read().splitlines() if f] or None
    if a.branch.startswith("dependabot/") or (files is not None and exempt(a.branch, files)):
        return 0
    rows = lines(a.tree)
    if walked(rows, sha9) >= 0 or skipped(rows, sha9) or walk_leaned_on(a.tree, base, full, rows):
        return 0
    print(f"pr-ship: no clean passing walk or logged skip of {sha9}")
    return 1


def _text_since_walk_cases() -> None:
    """The gate, ship and record on a throwaway repo: what a walk of an earlier commit of the branch still covers."""

    def g(*args: str) -> str:
        cmd = ["git", "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args]
        return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()

    made = itertools.count()

    def commit(*paths: str, text: str = "x\n") -> str:
        for name in paths:
            (Path(tmp) / name).parent.mkdir(parents=True, exist_ok=True)
            (Path(tmp) / name).write_text(text)
        g("add", "-A")
        # A message of its own: two equal commits made within one second are one sha.
        g("commit", "-q", "-m", f"c{next(made)}")
        return g("rev-parse", "HEAD")

    def start(branch: str) -> None:
        g("checkout", "-q", "-B", branch, walked_sha)

    def gate(sha: str, branch: str = "feat/x") -> int:
        a = argparse.Namespace(tree=tmp, ref=f"refs/heads/{branch}", branch=branch, sha=sha, since="")
        with contextlib.redirect_stdout(io.StringIO()):
            code = cmd_gate(a)
            assert cmd_ship(a) == (0 if code == 0 else 1) or branch == "feat/spent", f"ship disagrees on {branch}"
        return code

    def walk(sha: str, result: str = "pass") -> None:
        append(tmp, f"walk {sha[:9]} clean {result} j")

    saved = dict(os.environ)
    for key in [k for k in os.environ if k.startswith("GIT_") or k == "WALK_SKIP"]:
        del os.environ[key]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            g("init", "-q", "-b", "develop")
            base = commit("app.py", "docs/a.md")
            g("update-ref", "refs/remotes/origin/develop", base)
            g("checkout", "-q", "-b", "feat/x")
            walked_sha = commit("app.py", text="2\n")
            walk(walked_sha)
            for _ in range(MAX_PUSHES):
                append(tmp, f"push feat/x {walked_sha[:9]}")

            # 1: docs (test scripts too), changelog and markdown on a walked commit pass, past the push limit.
            g("mv", "docs/a.md", "docs/b.md")
            text = commit(
                "docs/usecases/s/test-uc-1.py",
                "changelog/a.json",
                "services/x/README.md",
                "services/x/CLAUDE.md",
                "services/x/TRAPS.md",
                "services/x/CONTRIBUTING.md",
                "CHANGELOG.md",
                "NOTES.md",
                ".claude/agents/a.md",
            )
            assert gate(text) == 0, "a text-only head needs no new walk"
            cmd_record(argparse.Namespace(tree=tmp, ref="refs/heads/feat/x", sha=text))
            assert lines(tmp)[-1] == f"push feat/x {text[:9]} leaned-on {walked_sha[:9]}", lines(tmp)[-1]

            # 2: the trees are compared: other files, a move into docs/ and a deletion need a walk; an undo does not.
            refused = (
                "config/a.json",
                ".github/workflows/a.yml",
                "package.json",
                "s/openapi.json",
                ".claude/agents/a.json",
                "services/kb-service/seed/fees.md",
                "scripts/sample-team/library/a.md",
                "examples/k/resources/documents/handbook.md",
                "services/x/OLDREADME.md",
            )
            assert not exempt("feat/x", ["services/kb-service/seed/fees.md"]), "product markdown is not exempt"
            for n, path in enumerate(refused):
                start(f"feat/other-{n}")
                assert gate(commit(path), f"feat/other-{n}") == 1, f"{path} is not text"
            start("feat/move")
            g("mv", "app.py", "docs/app.py")
            assert gate(commit(), "feat/move") == 1, "a move out of the code counts by its old name"
            start("feat/delete")
            g("rm", "-q", "app.py")
            assert gate(commit("docs/c.md"), "feat/delete") == 1, "a deleted code file counts"
            start("feat/undo")
            commit("app.py", text="3\n")
            assert gate(commit("app.py", text="2\n"), "feat/undo") == 0, "a change and its undo cancel out"

            # 3: a failed walk of a later commit, the head included, is not hidden by the older pass.
            start("feat/failed")
            middle = commit("docs/d.md")
            walk(middle, "fail")
            assert gate(middle, "feat/failed") == 1, "the head's own walk failed"
            top = commit("docs/e.md")
            assert gate(top, "feat/failed") == 1, "a failed walk in between"
            append(tmp, f"walk {middle[:9]} dirty pass j")
            assert gate(middle, "feat/failed") == 1, "a dirty pass does not undo a failed walk"
            assert gate(top, "feat/failed") == 1, "a dirty pass in between does not either"
            walk(middle)
            assert gate(middle, "feat/failed") == 0 and gate(top, "feat/failed") == 0, "a later clean pass does"

            # 4: develop merged over an unpushed commit: with code it needs a walk, with docs only it does not.
            for name, path, want in (("code", "lib.py", 1), ("docs", "docs/f.md", 0)):
                g("checkout", "-q", "-B", f"develop-{name}", base)
                g("update-ref", "refs/remotes/origin/develop", commit(path))
                start(f"feat/merge-{name}")
                commit("docs/g.md")
                g("merge", "-q", "--no-edit", f"develop-{name}")
                merge = g("rev-parse", "HEAD")
                assert gate(merge, f"feat/merge-{name}") == want, f"develop brought {name}"
                tree = g("rev-parse", f"{merge}^{{tree}}")
                stored = Path(tmp) / ".git/objects" / tree[:2] / tree[2:]
                assert only_brings_in_parents(tmp, merge), "a clean merge adds nothing of its own"
                stored.rename(f"{stored}.away")
                assert not only_brings_in_parents(tmp, merge), "a merge git cannot read is not known to add nothing"
                Path(f"{stored}.away").rename(stored)
            g("update-ref", "refs/remotes/origin/develop", base)

            # A diff git cannot read is neither exempt nor covered by an earlier walk.
            start("feat/broken")
            head = commit("app.py", text="4\n")
            g("config", "diff.algorithm", "bogus")
            try:
                assert gate(head, "feat/broken") == 1, "a diff git cannot read needs a walk"
            finally:
                g("config", "--unset", "diff.algorithm")

            # 5: a walked head's own push limit stands, and a walk of a commit the branch no longer has covers nothing.
            for _ in range(MAX_PUSHES):
                append(tmp, f"push feat/spent {walked_sha[:9]}")
            assert gate(walked_sha, "feat/spent") == 1, "the third push of the walked commit is still refused"
            g("checkout", "-q", "-B", "feat/rewritten", base)
            assert gate(commit("app.py", text="2\n# amended\n"), "feat/rewritten") == 1, "not an ancestor"
            g("checkout", "-q", "-B", "feat/reworded", base)
            commit("app.py", text="2\n")
            assert gate(commit("docs/h.md"), "feat/reworded") == 1, "same code, but the walk is on another commit"
    finally:
        os.environ.clear()
        os.environ.update(saved)


def self_test() -> int:
    _text_since_walk_cases()
    assert exempt("feat/x", [".github/a.yml", "docs/b.html", "README.md"])
    assert not exempt("feat/x", ["docs/a.md", "src/a.py"])
    assert exempt("dependabot/npm/x", ["src/a.py"])
    rows = [
        "walk aaaaaaaaa dirty pass j",
        "walk bbbbbbbbb clean fail j",
        "walk ccccccccc clean pass j1",
        "push b ccccccccc",
        "walk ddddddddd clean pass j",
        "walk ddddddddd clean fail j",
        "walk eeeeeeeee clean fail j",
        "walk eeeeeeeee clean pass j",
        "skip feat/x fffffffff reason",
    ]
    assert walked(rows, "aaaaaaaaa") == -1 and walked(rows, "bbbbbbbbb") == -1 and walked(rows, "ccccccccc") == 2
    ci = ["ci-local aaaaaaaaa pass", "ci-local bbbbbbbbb pass", "ci-local bbbbbbbbb fail"]
    assert ci_passed(ci, "aaaaaaaaa") and not ci_passed(ci, "bbbbbbbbb") and not ci_passed(ci, "ccccccccc")
    assert not covers_develop_diff("/nonexistent-tree", "HEAD", "HEAD"), "no merge base, no proof"
    assert walked(rows, "ddddddddd") == -1, "a later fail undoes an earlier pass"
    assert walked(rows, "eeeeeeeee") == 7, "a later pass restores it"
    assert failed(rows, "bbbbbbbbb") and not failed(rows, "eeeeeeeee"), "a later clean pass undoes a failure"
    assert skipped(rows, "fffffffff") and not skipped(rows, "ccccccccc")
    assert all(gated_ref(r) for r in ("refs/heads/feat/x", "refs/heads/hotfix/1.2.4", "feat/x"))
    assert not any(
        gated_ref(r)
        for r in (
            "refs/heads/main",
            "refs/heads/develop",
            "refs/heads/rc/1.2.3",
            "release/1.2.3",
            "refs/tags/v1",
        )
    )
    print("walk_log self-test: ok")
    return 0


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (
        ("log", cmd_log),
        ("has", cmd_has),
        ("ci-log", cmd_ci_log),
        ("ci-has", cmd_ci_has),
        ("gate", cmd_gate),
        ("record", cmd_record),
        ("ship", cmd_ship),
    ):
        p = sub.add_parser(name)
        p.add_argument("--tree", default=".")
        p.add_argument("--sha", required=True)
        if name == "ci-log":
            p.add_argument("--rc", type=int, required=True)
            p.add_argument("--partial", action="store_true")
            p.add_argument("--base", default=DEVELOP, help="the ref make ci-local planned from (BASE)")
        if name == "log":
            p.add_argument("--result", required=True, choices=["pass", "fail"])
            p.add_argument("--journey", required=True)
        if name in ("gate", "record"):
            # --branch is the older spelling of --ref; a bare branch name counts as refs/heads/<name>.
            p.add_argument("--ref", "--branch", dest="ref", required=True)
        if name == "ship":
            p.add_argument("--branch", required=True)
        if name == "gate":
            p.add_argument("--since", default="")
        p.set_defaults(fn=fn)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
