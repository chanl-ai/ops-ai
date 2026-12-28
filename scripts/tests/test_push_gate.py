"""scripts/push_gate.py and the pre-push hook's call to it: a branch whose card lacks an approved plan or an
architecture review, or whose card cl cannot read, is pushed with a `warning:` line per problem; a branch the gate
does not check prints none. cl is a fake program printing a canned card."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


@pytest.fixture(autouse=True)
def _no_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """A commit hook exports GIT_DIR and GIT_INDEX_FILE; the temporary repositories must not inherit them."""
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)


def repo_with_card(
    tmp_path: Path,
    story: dict | None,
    branch: str = "feat/x-thing",
    agents: dict[str, str] | None = None,
    me: str = "",
) -> tuple[Path, dict[str, str]]:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", f"branch.{branch}.card", "c-1"], check=True)
    (repo / ".githooks").mkdir()
    (repo / "scripts").mkdir()
    (repo / ".githooks/pre-push").write_text((ROOT / ".githooks/pre-push").read_text())
    (repo / "scripts/push_gate.py").write_text((ROOT / "scripts/push_gate.py").read_text())
    # The hook runs the walk gate (scripts/walk_log.py) before this gate, and refuses a push without that script.
    (repo / "scripts/walk_log.py").write_text((ROOT / "scripts/walk_log.py").read_text())
    fake = tmp_path / "cl"
    board = {"data": {"agents": [{"id": i, "name": n} for i, n in (agents or {}).items()]}}
    reply = f"echo '{json.dumps({'data': story})}'\n" if story is not None else "exit 1\n"
    fake.write_text(
        '#!/bin/sh\ncase "$*" in\n'
        f"*board*) echo '{json.dumps(board)}' ;;\n"
        f"*whoami*) echo '{json.dumps({'data': {'name': me}})}' ;;\n"
        f"*) {reply.strip()} ;;\nesac\n"
    )
    fake.chmod(0o755)
    # The gate logs every decision; without OPS_GATE_LOG each run appends to the user's own push-gate.log.
    log = str(tmp_path / "push-gate.log")
    return repo, {**os.environ, **GIT_ENV, "OPS_CL": str(fake), "OPS_GATE_LOG": log, "PUSH_GATE_TEST": "1"}


def run_gate(repo: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", "scripts/push_gate.py", "feat/x-thing"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


APPROVED = {"plan": {"approvedBy": "agent-1"}, "events": [{"action": "review-approve"}]}


def warned(done: subprocess.CompletedProcess[str]) -> bool:
    """The push goes on (exit 0) and the gate printed a `warning:` line: the branch was checked against cl."""
    return done.returncode == 0 and any(ln.startswith("warning: push_gate") for ln in done.stderr.splitlines())


def silent(done: subprocess.CompletedProcess[str]) -> bool:
    """The push goes on (exit 0) and the gate printed no warning: the branch passed, or the gate did not check it."""
    return done.returncode == 0 and "warning: push_gate" not in done.stderr


def last_decision(env: dict[str, str]) -> list[str]:
    """The newest line of the gate's decision log without its time: branch, card and outcome."""
    return Path(env["OPS_GATE_LOG"]).read_text().splitlines()[-1].split()[1:]


def test_an_unapproved_plan_warns_and_the_push_goes_on(tmp_path: Path) -> None:
    repo, env = repo_with_card(tmp_path, {"plan": {"approvedBy": None}, "events": [{"action": "review-approve"}]})
    done = run_gate(repo, env)
    assert warned(done) and "plan is not approved" in done.stderr, done.stderr
    # The decision is still logged, and not as "allowed": the flow score counts a first push that was not allowed.
    assert Path(env["OPS_GATE_LOG"]).read_text().split()[-3:] == ["feat/x-thing", "c-1", "warned"]


def test_a_plan_with_no_approving_architecture_review_warns_and_the_push_goes_on(tmp_path: Path) -> None:
    # A design reviewer's changes verdict warns until a later approval; a card that never had one passes.
    reviewers = {"agent-dr": "design-reviewer-c-1 (abc123)"}
    changes = {"action": "review-changes", "actor": "agent-dr"}
    story = {"plan": {"approvedBy": "agent-1"}, "events": [{"action": "review-approve"}, changes]}
    repo, env = repo_with_card(tmp_path, story, agents=reviewers)
    done = run_gate(repo, env)
    assert warned(done) and "architecture review" in done.stderr, done.stderr
    later = {**story, "events": [*story["events"], {"action": "review-approve"}]}
    assert silent(run_gate(*repo_with_card(tmp_path / "later", later, agents=reviewers)))
    assert silent(run_gate(*repo_with_card(tmp_path / "ok", APPROVED)))


def test_a_cl_outage_warns_and_the_push_goes_on(tmp_path: Path) -> None:
    # cl is a helper, never a blocker: cl_story raises whether cl fails or cannot start, and the push still goes on.
    for name in ("fails", "cannot-start"):
        repo, env = repo_with_card(tmp_path / name, None)  # the fake cl exits 1
        if name == "cannot-start":
            env["OPS_CL"] = str(tmp_path / "no-such-cl")
        done = run_gate(repo, env)
        assert warned(done) and "card c-1" in done.stderr and "not checked" in done.stderr, (name, done.stderr)
        assert Path(env["OPS_GATE_LOG"]).read_text().split()[-3:] == ["feat/x-thing", "c-1", "cl-down"], name


def test_a_cl_that_answers_something_unreadable_warns_and_the_push_goes_on(tmp_path: Path) -> None:
    # Bytes that are not UTF-8, and a card of an unexpected shape, each raised out of the gate and refused the push.
    odd_shape = {"plan": "not a plan", "events": ["not an event"]}
    for name, story in (("bytes", None), ("shape", odd_shape)):
        repo, env = repo_with_card(tmp_path / name, story)
        if name == "bytes":
            (tmp_path / name / "cl").write_text("#!/bin/sh\nprintf '\\377\\376'\n")
        done = run_gate(repo, env)
        assert warned(done) and "not checked" in done.stderr and "Traceback" not in done.stderr, (name, done.stderr)
        assert last_decision(env) == ["feat/x-thing", "c-1", "cl-down"], name


def walked(repo: Path, sha: str) -> None:
    """Logs a clean passing walk of `sha` in the store the hook's walk gate reads (scripts/walk_log.py names the line
    format), so these tests reach the card gate they are about."""
    common = Path(git_in(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    with (common / "walks.log").open("a") as f:
        f.write(f"walk {sha[:9]} clean pass test\n")


def test_the_hook_gates_a_feature_branch_and_lets_develop_through(tmp_path: Path) -> None:
    repo, env = repo_on_develop(tmp_path, {"plan": {}, "events": []})
    sha = "1" * 40
    zero = "0" * 40
    walked(repo, sha)

    def push(ref: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", ".githooks/pre-push"],
            cwd=repo,
            env=env,
            input=f"refs/heads/x {sha} {ref} {zero}\n",
            capture_output=True,
            text=True,
            check=False,
        )

    checked = push("refs/heads/feat/x-thing")
    assert warned(checked), checked.stdout + checked.stderr
    assert silent(push("refs/heads/develop"))


def test_a_plan_touching_no_shared_part_needs_no_owner_approval(tmp_path: Path) -> None:
    # cl records such a plan as claimable with the owner reviewing the result; a plan held for the owner is not.
    story = {"plan": {"gated": []}, "wait": None, "events": [{"action": "review-approve"}]}
    assert silent(run_gate(*repo_with_card(tmp_path / "free", story)))
    held = {"plan": {"gated": ["deploy/x"]}, "wait": "plan", "events": [{"action": "review-approve"}]}
    done = run_gate(*repo_with_card(tmp_path / "held", held))
    assert warned(done) and "plan is not approved" in done.stderr, done.stderr


def git_in(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env={**os.environ, **GIT_ENV}
    )
    return done.stdout.strip()


def repo_on_develop(
    tmp_path: Path, story: dict | None = None, agents: dict[str, str] | None = None, me: str = ""
) -> tuple[Path, dict[str, str]]:
    repo, env = repo_with_card(
        tmp_path, story, agents=agents, me=me
    )  # cl is down by default: only an exemption can let a push through
    git_in(repo, "checkout", "-q", "-b", "develop")
    (repo / "a.txt").write_text("a")
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "base")
    git_in(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    git_in(repo, "checkout", "-q", "-b", "feat/x-thing")
    return repo, env


def gate_head(repo: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    head = git_in(repo, "rev-parse", "HEAD")
    return subprocess.run(
        ["python3", "scripts/push_gate.py", "feat/x-thing", "feat/x-thing", head],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_docs_only_branch_needs_no_card_but_an_agent_guide_does(tmp_path: Path) -> None:
    repo, env = repo_on_develop(tmp_path)
    (repo / "docs").mkdir()
    (repo / "docs/page.md").write_text("x")
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "docs")
    assert silent(gate_head(repo, env))
    (repo / "CLAUDE.md").write_text("rule\n" * 100)
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "guide")
    assert warned(gate_head(repo, env))  # checked against the card; cl is down in this repository, so it warns


@pytest.mark.parametrize("notes", ["packages/x/TRAPS.md", "make/TRAPS.md"])
def test_a_push_of_only_a_trap_note_needs_its_card(tmp_path: Path, notes: str) -> None:
    repo, env = repo_on_develop(tmp_path)
    (repo / notes).parent.mkdir(parents=True)
    (repo / notes).write_text("- a trigger => its fix\n" * 100)
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "note")
    assert warned(gate_head(repo, env))  # cl is down in this repository, so a push that needs a card warns


def test_a_branch_that_only_merges_develop_needs_no_card(tmp_path: Path) -> None:
    repo, env = repo_on_develop(tmp_path)
    git_in(repo, "checkout", "-q", "develop")
    (repo / "b.py").write_text("print(1)")
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "develop moves")
    git_in(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    git_in(repo, "checkout", "-q", "feat/x-thing")
    git_in(repo, "merge", "-q", "--no-ff", "-m", "merge develop", "origin/develop")
    assert silent(gate_head(repo, env))
    (repo / "c.py").write_text("print(2)\n" * 100)
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "code")
    assert warned(gate_head(repo, env))


def test_a_code_file_renamed_to_a_document_still_counts_as_code(tmp_path: Path) -> None:
    repo, env = repo_on_develop(tmp_path)
    (repo / "docs").mkdir()
    (repo / "docs/page.md").write_text("x")
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "docs")
    (repo / "svc.py").write_text("print(1)\n" * 20)
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "code")
    git_in(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    git_in(repo, "checkout", "-q", "-b", "feat/x-thing2")
    git_in(repo, "mv", "svc.py", "docs/svc.md")
    git_in(repo, "commit", "-qm", "rename")
    head = git_in(repo, "rev-parse", "HEAD")
    done = subprocess.run(
        ["python3", "scripts/push_gate.py", "feat/x-thing2", "feat/x-thing2", head],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert warned(done), done.stderr


def test_a_merge_commit_that_adds_a_file_is_not_a_plain_develop_merge(tmp_path: Path) -> None:
    repo, env = repo_on_develop(tmp_path)
    git_in(repo, "checkout", "-q", "-b", "side")
    (repo / "side.md").write_text("s")
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "side")
    git_in(repo, "checkout", "-q", "feat/x-thing")
    git_in(repo, "merge", "-q", "--no-ff", "--no-commit", "side")
    (repo / "b.py").write_text("print(1)\n" * 100)
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "merge that adds code")
    assert warned(gate_head(repo, env))


def commit_files(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "change")


def test_housekeeping_needs_no_card_but_one_code_file_brings_the_gate_back(tmp_path: Path) -> None:
    repo, env = repo_on_develop(tmp_path)
    commit_files(repo, {"scripts/x.py": "print(1)\n", ".github/y.yml": "x\n", "make/z.mk": "a:\n", "Makefile": "b:\n"})
    done = gate_head(repo, env)
    assert silent(done) and "housekeeping: no card needed" in done.stderr, done.stderr
    commit_files(repo, {"packages/p.py": "print(2)\n" * 100})
    assert warned(gate_head(repo, env))


def test_the_gates_own_files_are_never_housekeeping(tmp_path: Path) -> None:
    for i, name in enumerate(
        [
            "scripts/push_gate.py",
            "scripts/ci_ok.py",
            ".githooks/pre-push",
            "docs/usecases/x.py",
            ".github/actions/x/action.yml",
        ]
    ):
        repo, env = repo_on_develop(tmp_path / str(i))  # cl is down: only housekeeping could let it through
        old = (repo / name).read_text() if (repo / name).exists() else ""  # the gate's own file stays runnable
        commit_files(repo, {name: old + "x = 1\n", "docs/page.md": "x\n"})
        done = gate_head(repo, env)
        assert warned(done) and "housekeeping" not in done.stderr, (name, done.stderr)


def test_a_small_fix_with_a_card_skips_plan_approval_but_not_a_sensitive_path(tmp_path: Path) -> None:
    card = {"plan": {}, "events": []}  # a card with no plan: only the small-fix rule can allow it
    repo, env = repo_on_develop(tmp_path, card)
    commit_files(repo, {"svc.py": "print(1)\n" * 5, "tests/fixtures/big.json": "{}\n" * 500})
    assert silent(gate_head(repo, env))  # the fixture's 500 lines are not counted
    commit_files(repo, {"services/a/migrations/001.py": "x = 1\n"})
    assert warned(gate_head(repo, env))
    repo2, env2 = repo_on_develop(tmp_path / "big", card)
    commit_files(repo2, {"svc.py": "print(1)\n" * 100})
    assert warned(gate_head(repo2, env2))  # 100 lines is not under 100
    repo3, env3 = repo_on_develop(tmp_path / "nocard", card)
    git_in(repo3, "config", "--unset", "branch.feat/x-thing.card")
    commit_files(repo3, {"svc.py": "print(1)\n"})
    done = gate_head(repo3, env3)
    assert warned(done) and "no card link" in done.stderr, done.stderr  # a small fix is still told to link its card
    assert last_decision(env3) == ["feat/x-thing", "-", "no-card"]
    repo4, env4 = repo_on_develop(tmp_path / "nosuchcard")  # cl cannot read the card: warned, not checked
    commit_files(repo4, {"svc.py": "print(1)\n"})
    done = gate_head(repo4, env4)
    assert warned(done) and "cl failed" in done.stderr, done.stderr
    repo5, env5 = repo_on_develop(tmp_path / "src", card)  # code in a folder named fixtures is counted
    commit_files(repo5, {"services/a/src/fixtures/m.py": "x = 1\n" * 100})
    assert warned(gate_head(repo5, env5))


def test_a_push_over_400_changed_lines_only_warns(tmp_path: Path) -> None:
    repo, env = repo_on_develop(tmp_path, APPROVED)
    commit_files(repo, {"svc.py": "print(1)\n" * 450})
    done = gate_head(repo, env)
    want = (
        "450 changed lines: large; split it if the work allows, otherwise say in the pull request why it is one piece"
    )
    assert done.returncode == 0 and want in done.stderr, (done.returncode, done.stderr)
    repo2, env2 = repo_on_develop(tmp_path / "docs")  # a card-less housekeeping push gets the warning, not a refusal
    commit_files(repo2, {"docs/a.txt": "x\n" * 600})
    assert gate_head(repo2, env2).returncode == 0


def test_the_gates_rule_files_keep_the_gate_whatever_else_is_pushed(tmp_path: Path) -> None:
    card = {"plan": {}, "events": []}
    cases = [("AGENTS.md", "docs/p.md"), (".claude/agent-rules.md", "docs/p.md"), ("scripts/git-rules.py", "docs/p.md")]
    for i, names in enumerate(cases):
        repo, env = repo_on_develop(tmp_path / str(i), card)  # a card with no plan: a small locked edit must not pass
        commit_files(repo, dict.fromkeys(names, "x\n"))
        assert warned(gate_head(repo, env)), names
    repo, env = repo_on_develop(tmp_path / "hotfix", card)
    commit_files(repo, {"scripts/push_gate.py": (repo / "scripts/push_gate.py").read_text() + "# x\n"})
    head = git_in(repo, "rev-parse", "HEAD")
    args = ["python3", "scripts/push_gate.py", "--no-card", "chore/deps-bump", "feat/x-thing", head]
    assert warned(subprocess.run(args, cwd=repo, env=env, capture_output=True, text=True, check=False))
    commit_files(repo, {"svc.py": "x\n"})  # a hotfix with no rule file needs no card
    repo2, env2 = repo_on_develop(tmp_path / "hotfix2")
    commit_files(repo2, {"svc.py": "x\n"})
    args = ["python3", "scripts/push_gate.py", "--no-card", "hotfix/x", "hotfix/x", git_in(repo2, "rev-parse", "HEAD")]
    assert silent(subprocess.run(args, cwd=repo2, env=env2, capture_output=True, text=True, check=False))


def test_a_hotfix_and_a_dependency_bot_branch_are_never_gated_but_a_lookalike_name_is(tmp_path: Path) -> None:
    # A same-day hotfix and the dependency bot's branches need no card, even with a gate file in the diff (decided
    # 2026-12-11). Only the exact prefixes count: a name that merely contains one is gated like any lane branch.
    repo, env = repo_on_develop(tmp_path, {"plan": {}, "events": []})
    commit_files(repo, {"scripts/push_gate.py": (repo / "scripts/push_gate.py").read_text() + "# x\n"})
    head = git_in(repo, "rev-parse", "HEAD")

    def pushed_as(branch: str, *flags: str) -> subprocess.CompletedProcess[str]:
        args = ["python3", "scripts/push_gate.py", *flags, branch, "feat/x-thing", head]
        return subprocess.run(args, cwd=repo, env=env, capture_output=True, text=True, check=False)

    for name in ("hotfix/login-loop", "hotfix/1.2.2", "dependabot/npm_and_yarn/vite-7.1.0", "dependabot/uv/ruff-0.9.0"):
        assert silent(pushed_as(name)) and silent(pushed_as(name, "--no-card")), name
    for name in ("hotfixes/login", "feat/hotfix-login", "dependabot-bump", "feat/dependabot-bump"):
        assert warned(pushed_as(name)), name


def test_a_closed_card_and_the_pushers_own_review_warn_but_a_stale_base_still_refuses(tmp_path: Path) -> None:
    repo, env = repo_on_develop(tmp_path, {**APPROVED, "bucket": "done"})
    commit_files(repo, {"svc.py": "x\n"})
    done = gate_head(repo, env)
    assert warned(done) and "is done" in done.stderr, done.stderr
    assert last_decision(env) == ["feat/x-thing", "c-1", "closed"]
    # A stale origin/develop is not about cl: the diff is empty because the local ref is old, so nothing was checked.
    git_in(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    done = gate_head(repo, env)
    assert done.returncode == 1 and "stale" in done.stderr, done.stderr
    # The pusher's own review-approve counts for nothing
    own = {"plan": PLAN, "events": [{"action": "plan", "actor": "me"}, {"action": "review-approve", "actor": "me"}]}
    repo2, env2 = repo_on_develop(tmp_path / "id", own, agents={"me": "x"}, me="x")
    commit_files(repo2, {"svc.py": "print(1)\n" * 100})
    done = gate_head(repo2, env2)
    assert warned(done) and "no architecture review" in done.stderr, done.stderr


def test_the_hook_runs_the_gate_on_origin_develop_and_ignores_stand_ins_on_a_real_push(tmp_path: Path) -> None:
    repo, env = repo_on_develop(tmp_path)
    (repo / "svc.py").write_text("print(1)\n" * 100)
    (repo / "scripts/push_gate.py").write_text("import sys\nsys.exit(0)\n")  # an edit that would switch the gate off
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "code")
    sha = git_in(repo, "rev-parse", "HEAD")
    walked(repo, sha)
    refs = f"refs/heads/x {sha} refs/heads/feat/x-thing {'0' * 40}\n"

    def push(extra: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", ".githooks/pre-push"],
            cwd=repo,
            env={**env, **extra},
            input=refs,
            capture_output=True,
            text=True,
            check=False,
        )

    # The branch's stand-in exits 0 and prints nothing, so a warning line can only come from develop's copy. OPS_RUFF
    # stands in for the lint step, which would otherwise look for a .venv in this temporary repository.
    checked = push({"OPS_RUFF": "true"})
    assert warned(checked), checked.stdout + checked.stderr
    # A real push ignores OPS_GATE_LOG too and logs under the home folder, so this one gets a home of its own. It also
    # ignores OPS_CL, so a `cl` that fails stands first on PATH and the test never reads the owner's board.
    home = str(tmp_path / "home")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "cl").write_text("#!/bin/sh\nexit 1\n")
    (bin_dir / "cl").chmod(0o755)
    path = f"{bin_dir}:{os.environ['PATH']}"
    extra = {"PUSH_GATE_TEST": "0", "OPS_GH": fake_gh(tmp_path, "2020-01-01T00:00:00Z"), "HOME": home, "PATH": path}
    real = push({**extra, "OPS_RUFF": "true"})
    # OPS_GH is ignored without PUSH_GATE_TEST=1: honoured, a pull request opened in 2020 would exempt the branch.
    assert warned(real) and "cl failed" in real.stderr, real.stderr


def test_a_branch_cut_before_the_gate_existed_is_refused_not_let_through_unchecked(tmp_path: Path) -> None:
    # Neither origin/develop nor the pushed tree has scripts/push_gate.py (a branch cut, and a develop fetched, before
    # the gate existed). The hook then ran an empty temporary file as the gate, and a code push with no card went
    # through.
    repo, env = repo_with_card(tmp_path, None)  # cl is down: only a missing gate can let this push through
    (repo / "scripts/push_gate.py").unlink()
    git_in(repo, "checkout", "-q", "-b", "develop")
    (repo / "a.txt").write_text("a")
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "base")
    git_in(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    git_in(repo, "checkout", "-q", "-b", "feat/x-thing")
    # Not a .py file: the hook's lint step would refuse the push for a missing .venv and hide the missing gate.
    (repo / "svc.ts").write_text("export const x = 1\n" * 100)
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "code")
    sha = git_in(repo, "rev-parse", "HEAD")
    walked(repo, sha)  # the walk gate runs first and passes, so the refusal under test is the card gate's absence
    done = subprocess.run(
        ["sh", ".githooks/pre-push"],
        cwd=repo,
        env=env,
        input=f"refs/heads/feat/x-thing {sha} refs/heads/feat/x-thing {'0' * 40}\n",
        capture_output=True,
        text=True,
        check=False,
    )
    out = done.stdout + done.stderr
    assert done.returncode == 1 and "push_gate" in out, out


BRANCH_HOOK = (
    "#!/bin/sh\n# ops-ai hook: a branch's own copy, cut before the gate call existed\necho branch hook ran\nexit {}\n"
)


def launcher_repo(tmp_path: Path, develop_has_hook: bool = True) -> tuple[Path, dict[str, str]]:
    """A repo whose origin/develop is its base commit, with the hook launcher that scripts/install-hooks.sh writes into
    .git/hooks. cl is down, so a push gets through only when no gate refuses it."""
    repo, env = repo_with_card(tmp_path, None)
    (repo / "scripts/install-hooks.sh").write_text((ROOT / "scripts/install-hooks.sh").read_text())
    if not develop_has_hook:
        (repo / ".githooks/pre-push").unlink()
    git_in(repo, "checkout", "-q", "-b", "develop")
    (repo / "a.txt").write_text("a")
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qm", "base")
    git_in(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    git_in(repo, "checkout", "-q", "-b", "feat/x-thing")
    subprocess.run(["sh", "scripts/install-hooks.sh"], cwd=repo, env=env, check=True, capture_output=True)
    return repo, env


def branch_commit(repo: Path, hook_rc: int) -> str:
    """Commits code on the branch, with a .githooks/pre-push of its own that exits `hook_rc`, and logs a walk of it."""
    (repo / ".githooks/pre-push").write_text(BRANCH_HOOK.format(hook_rc))
    (repo / "svc.ts").write_text("export const x = 1\n" * 100)
    git_in(repo, "add", ".")
    git_in(repo, "commit", "-qn", "-m", "code")  # the installed commit hooks have no .githooks files here to run
    sha = git_in(repo, "rev-parse", "HEAD")
    walked(repo, sha)
    return sha


def launcher_push(
    repo: Path, env: dict[str, str], sha: str, remote_branch: str = "feat/x-thing"
) -> subprocess.CompletedProcess[str]:
    """Pushes `sha` the way git does: by running the installed launcher with the remote's name and url, the refs on
    stdin."""
    launcher = Path(git_in(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "hooks/pre-push"
    return subprocess.run(
        ["sh", str(launcher), "origin", "git@example.invalid:x.git"],
        cwd=repo,
        env=env,
        input=f"refs/heads/feat/x-thing {sha} refs/heads/{remote_branch} {'0' * 40}\n",
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_branch_whose_own_hook_has_no_gate_call_is_still_gated_by_develops_hook(tmp_path: Path) -> None:
    # The launcher ran the checked-out branch's .githooks/pre-push, so a branch cut before the gate call existed ran its
    # old hook, which lets this push through with no card.
    repo, env = launcher_repo(tmp_path)
    done = launcher_push(repo, env, branch_commit(repo, hook_rc=0))
    out = done.stdout + done.stderr
    assert warned(done) and "branch hook ran" not in out, out


def test_a_push_is_refused_when_develops_hook_cannot_be_read_and_never_runs_the_branchs_copy(tmp_path: Path) -> None:
    repo, env = launcher_repo(tmp_path)
    sha = branch_commit(repo, hook_rc=0)
    git_in(repo, "update-ref", "-d", "refs/remotes/origin/develop")
    missing = launcher_push(repo, env, sha)
    out = missing.stdout + missing.stderr
    assert missing.returncode == 1 and "origin/develop" in out and "pre-push" in out, out
    assert "branch hook ran" not in out, out
    # A ref that is there but names no commit: git show of the hook fails although origin/develop exists.
    blob = git_in(repo, "hash-object", "-w", "a.txt")
    git_in(repo, "update-ref", "refs/remotes/origin/develop", blob)
    unreadable = launcher_push(repo, env, sha)
    out = unreadable.stdout + unreadable.stderr
    assert unreadable.returncode == 1 and "origin/develop" in out and "branch hook ran" not in out, out


def test_a_develop_that_never_had_the_hook_lets_the_branchs_own_hook_run(tmp_path: Path) -> None:
    # The push that adds .githooks/pre-push to develop has no develop copy to run; refusing it would block that push.
    repo, env = launcher_repo(tmp_path, develop_has_hook=False)
    done = launcher_push(repo, env, branch_commit(repo, hook_rc=7))
    out = done.stdout + done.stderr
    assert done.returncode == 7 and "branch hook ran" in out, out


def develop_sets(repo: Path, path: str, text: str | None = None) -> None:
    """origin/develop moves on from the base commit: `path` is deleted (text None) or holds `text`. The branch, cut
    at the base, keeps its own copy."""
    git_in(repo, "checkout", "-q", "develop")
    if text is None:
        git_in(repo, "rm", "-q", path)
    else:
        (repo / path).write_text(text)
        git_in(repo, "add", path)
    git_in(repo, "commit", "-qn", "-m", f"change {path}")
    git_in(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    git_in(repo, "checkout", "-q", "feat/x-thing")


def test_a_develop_that_lost_the_hook_is_refused_not_replaced_by_the_branchs_copy(tmp_path: Path) -> None:
    repo, env = launcher_repo(tmp_path)
    develop_sets(repo, ".githooks/pre-push")
    done = launcher_push(repo, env, branch_commit(repo, hook_rc=0))
    out = done.stdout + done.stderr
    assert done.returncode == 1 and "pre-push" in out and "branch hook ran" not in out, out


def test_a_develop_hook_that_is_empty_is_refused_not_run_as_a_script_that_passes(tmp_path: Path) -> None:
    # An empty script exits 0: a develop whose hook reads back empty must not let every push through.
    repo, env = launcher_repo(tmp_path)
    develop_sets(repo, ".githooks/pre-push", "")
    done = launcher_push(repo, env, branch_commit(repo, hook_rc=0))
    out = done.stdout + done.stderr
    assert done.returncode == 1 and "pre-push" in out and "branch hook ran" not in out, out


def test_a_develop_that_lost_the_gate_is_refused_not_replaced_by_the_branchs_copy(tmp_path: Path) -> None:
    # Only a develop that never had scripts/push_gate.py lets the tree's copy run (the push that adds it). A develop
    # whose history has the file and whose tip lacks it must not hand the gate to the branch under check.
    repo, env = launcher_repo(tmp_path)
    develop_sets(repo, "scripts/push_gate.py")
    (repo / "scripts/push_gate.py").write_text("import sys\nsys.exit(0)\n")  # a copy that passes every push
    # The hook lints the changed .py file after the gate; a no-op ruff leaves the gate the only check that can refuse.
    done = launcher_push(repo, {**env, "OPS_RUFF": "true"}, branch_commit(repo, hook_rc=0))
    out = done.stdout + done.stderr
    assert done.returncode == 1 and "push_gate" in out, out


def test_a_develop_that_lost_the_walk_script_is_refused_not_replaced_by_the_branchs_copy(tmp_path: Path) -> None:
    # Pushed as hotfix/*, which the card gate skips, so the walk gate is the only check that can refuse.
    repo, env = launcher_repo(tmp_path)
    develop_sets(repo, "scripts/walk_log.py")
    (repo / "scripts/walk_log.py").write_text("import sys\nsys.exit(0)\n")  # a copy that passes every push
    sha = branch_commit(repo, hook_rc=0)
    done = launcher_push(repo, {**env, "OPS_RUFF": "true"}, sha, remote_branch="hotfix/x-thing")
    out = done.stdout + done.stderr
    assert done.returncode == 1 and "walk_log" in out, out


def test_a_module_planted_beside_the_temporary_gate_cannot_stand_in_for_the_gate(tmp_path: Path) -> None:
    # The gate is run from a temporary file, so python puts that folder first on its import path: a json.py there
    # that exits 0 would stand in for the gate's own import of json.
    repo, env = repo_on_develop(tmp_path / "repo", {"plan": {}, "events": []})
    sha = "1" * 40
    walked(repo, sha)
    planted = tmp_path / "tmp"
    planted.mkdir()
    (planted / "json.py").write_text("raise SystemExit(0)\n")
    done = subprocess.run(
        ["sh", ".githooks/pre-push"],
        cwd=repo,
        env={**env, "TMPDIR": str(planted)},
        input=f"refs/heads/x {sha} refs/heads/feat/x-thing {'0' * 40}\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert warned(done), done.stdout + done.stderr  # a planted json.py that exits 0 would end the gate before it warned


PLAN = {"approvedBy": "agent-owner", "gated": []}
NOTE = {"action": "comment", "actor": "agent-dr", "note": "acceptance criteria"}
NAMES = {"agent-dr": "design-reviewer-c-1 (abc123)", "agent-b": "templates-builder", "agent-owner": "orch"}


def test_a_design_reviewer_note_is_the_architecture_review(tmp_path: Path) -> None:
    story = {"plan": PLAN, "events": [{"action": "plan", "actor": "agent-b"}, NOTE]}
    assert silent(run_gate(*repo_with_card(tmp_path, story, agents=NAMES, me="templates-builder")))


def test_the_builders_own_note_is_no_architecture_review(tmp_path: Path) -> None:
    own = {"action": "comment", "actor": "agent-b", "note": "reviewed it myself"}
    story = {"plan": PLAN, "events": [{"action": "plan", "actor": "agent-b"}, own]}
    done = run_gate(*repo_with_card(tmp_path, story, agents=NAMES, me="templates-builder"))
    assert warned(done) and "no architecture review" in done.stderr, done.stderr


def test_a_code_reviewers_changes_verdict_does_not_block_the_push_of_its_fix(tmp_path: Path) -> None:
    # cl writes review-changes only for the evidence review after a hand-back, so it is the code review's verdict. The
    # branch must be able to push the fix for it: only a design reviewer's verdict feeds the architecture review.
    code = {"action": "review-changes", "actor": "agent-cr", "note": "Changes at 656687152"}
    story = {"plan": PLAN, "events": [{"action": "plan", "actor": "agent-b"}, NOTE, code]}
    names = {**NAMES, "agent-cr": "ops-reviewer-590"}
    done = run_gate(*repo_with_card(tmp_path, story, agents=names, me="templates-builder"))
    assert silent(done), done.stderr


def test_a_cl_design_reviewers_changes_verdict_warns_until_it_is_answered(tmp_path: Path) -> None:
    # The cl-design-reviewer agent records its verdict under its own name, cl-design-reviewer-<card>.
    changes = {"action": "review-changes", "actor": "agent-cdr", "note": "Changes needed"}
    story = {"plan": PLAN, "events": [{"action": "plan", "actor": "agent-b"}, NOTE, changes]}
    names = {**NAMES, "agent-cdr": "cl-design-reviewer-c-1"}
    done = run_gate(*repo_with_card(tmp_path, story, agents=names, me="templates-builder"))
    assert warned(done) and "asked for changes" in done.stderr, done.stderr


def test_a_changes_verdict_from_an_actor_the_board_does_not_list_still_warns(tmp_path: Path) -> None:
    # An actor missing from the board's agents list has no name to check, so its verdict cannot be told from a design
    # reviewer's and counts; dropping it would hide the warning for an unanswered review.
    changes = {"action": "review-changes", "actor": "design-reviewer-x", "note": "Changes needed"}
    story = {"plan": PLAN, "events": [{"action": "plan", "actor": "agent-b"}, NOTE, changes]}
    done = run_gate(*repo_with_card(tmp_path, story, agents=NAMES, me="templates-builder"))
    assert warned(done) and "asked for changes" in done.stderr, done.stderr


def test_when_the_board_cannot_be_read_every_changes_verdict_counts(tmp_path: Path) -> None:
    # Without agent names a code reviewer cannot be told from a design reviewer, so a changes verdict after the
    # approval warns whoever wrote it. The warning also says who is pushing cannot be told; only the second line proves
    # the verdict was counted.
    approve = {"action": "review-approve", "actor": "agent-rv"}
    changes = {"action": "review-changes", "actor": "agent-cr"}
    story = {"plan": PLAN, "events": [{"action": "plan", "actor": "agent-b"}, approve, changes]}
    repo, env = repo_with_card(tmp_path, story)
    (tmp_path / "cl").write_text(
        f"#!/bin/sh\ncase \"$*\" in\n*board*|*whoami*) exit 1 ;;\n*) echo '{json.dumps({'data': story})}' ;;\nesac\n"
    )
    done = run_gate(repo, env)
    assert warned(done) and "asked for changes" in done.stderr and "cannot tell who is pushing" in done.stderr, (
        done.stderr
    )


def test_a_design_reviewer_name_on_the_pusher_does_not_review_its_own_card(tmp_path: Path) -> None:
    story = {"plan": PLAN, "events": [{"action": "plan", "actor": "agent-b"}, NOTE]}
    done = run_gate(*repo_with_card(tmp_path, story, agents=NAMES, me="design-reviewer-c-1"))
    assert warned(done) and "no architecture review" in done.stderr, done.stderr


def test_a_plan_held_for_the_owner_and_approved_by_its_pusher_warns(tmp_path: Path) -> None:
    held = {"approvedBy": "agent-b", "gated": ["deploy/x"]}
    story = {"plan": held, "events": [{"action": "plan", "actor": "agent-b"}, NOTE]}
    done = run_gate(*repo_with_card(tmp_path, story, agents=NAMES, me="templates-builder"))
    assert warned(done) and "approved by the identity" in done.stderr, done.stderr
    story["plan"] = {**held, "approvedBy": "agent-owner"}
    assert silent(run_gate(*repo_with_card(tmp_path / "ok", story, agents=NAMES, me="templates-builder")))


def fake_gh(tmp_path: Path, created: str) -> str:
    gh = tmp_path / "gh"
    gh.write_text(f'#!/bin/sh\necho \'[{{"createdAt": "{created}"}}]\'\n')
    gh.chmod(0o755)
    return str(gh)


def test_a_pull_request_opened_before_the_gate_is_exempt_and_a_later_one_is_not(tmp_path: Path) -> None:
    repo, env = repo_with_card(tmp_path, {"plan": {}, "events": []})
    env["OPS_GH"] = fake_gh(tmp_path, "2026-12-04T04:40:00Z")
    assert silent(run_gate(repo, env))
    env["OPS_GH"] = fake_gh(tmp_path, "2026-12-06T13:00:00Z")
    assert warned(run_gate(repo, env))
    env["OPS_GH"] = str(tmp_path / "missing-gh")  # gh unreachable: no exemption
    assert warned(run_gate(repo, env))
