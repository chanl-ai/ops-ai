"""The warning for a change with more tests than its budget (scripts/check_test_budget.py), by failure mode: a change
over its budget is silent; one that only moves, renames or deletes tests, or brings another change's tests in with a
merge, is warned about, so the line is ignored; and the check stops a change instead of warning."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# The runner's own event and base would be read as this repository's.
ENV = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "GIT_")) and k != "BASE_SHA"} | {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.example",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.example",
}  # fmt: skip


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, env=ENV, capture_output=True, check=True)


def write(repo: Path, name: str, text: str) -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text)


def commit(repo: Path) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "x", "--allow-empty")


def check(repo: Path, base: str = "", **env: str) -> str:
    """The one line the check prints; it never fails, whatever it is given."""
    script = [sys.executable, str(ROOT / "scripts/check_test_budget.py"), "--root", str(repo), "--base", base]
    done = subprocess.run(script, env=ENV | env, capture_output=True, text=True, check=False)
    assert done.returncode == 0 and done.stdout.count("\n") == 1, done.stdout + done.stderr
    return done.stdout


def python(first: int, last: int, name: str = "test_rule") -> str:
    return "".join(f"def {name}_{n}():\n    assert rule({n})\n\n" for n in range(first, last))


def script(first: int, last: int) -> str:
    return "".join(f"test('rule {n}', () => {{\n  ok(rule({n}));\n}});\n" for n in range(first, last))


def test_a_change_over_its_test_budget_is_warned_about_once_and_one_within_it_is_not(tmp_path: Path) -> None:
    origin, repo = tmp_path / "origin", tmp_path / "repo"
    origin.mkdir()
    git(origin, "init", "-qb", "develop")
    write(origin, "tests/test_old.py", python(0, 4))
    write(origin, "src/old.test.ts", script(0, 4))
    commit(origin)
    git(tmp_path, "clone", "-q", str(origin), "repo")

    # Moved to another file, renamed, and deleted: none is new.
    write(repo, "tests/test_moved.py", python(0, 2) + python(2, 3, "test_renamed"))
    write(repo, "src/moved.test.mjs", script(0, 1) + "test('rule 1', () => ok(changed()));\n")
    (repo / "tests/test_old.py").unlink()
    (repo / "src/old.test.ts").unlink()
    commit(repo)
    assert "warning" not in check(repo) and "new tests: 0" in check(repo)

    # Another change's tests come in with a merge of develop.
    write(origin, "tests/test_theirs.py", python(100, 130))
    commit(origin)
    git(repo, "pull", "-q", "--no-rebase", "--no-edit")
    # Three in Python, one of them with many inputs, and two in TypeScript, one in a loop: five, the budget. What only
    # reads like a test is none.
    inputs = "@pytest.mark.parametrize('n', range(50))\ndef test_inputs(n):\n    assert rule(n)\n"
    # A class counts for its name or for its base; its helper is no test.
    held = "class Rules(unittest.TestCase):\n    def test_in_a_class(self): ...\n    def helper(self): ...\n"
    named = "class TestRule:\n    def test_in_another(self): ...\n"
    write(repo, "tests/test_new.py", inputs + held + named)
    write(repo, "sdk/python/src/ops_ai/_generated/test_made.py", python(40, 60))
    comments = "// test('no')\n/*\ntest('nor this', no);\n*/\n"
    write(repo, "src/new.test.ts", script(20, 21) + "for (const n of all)\n  test(`rule ${n}`, () => {});\n" + comments)
    write(repo, "src/app.py", "def test_connection(): ...\n")
    # A file that gains nothing keeps the tests it had.
    write(repo, "tests/test_theirs.py", python(100, 130) + "LIMIT = 1\n")
    commit(repo)
    assert "new tests: 5, budget: 5 for a small change" in check(repo)

    # Every kind of file and of test counts, each one alone, once it is staged.
    for name, text in {
        "tests/rule_test.py": "async def test_later():\n    assert await rule(1)\n",
        "src/rule.spec.ts": script(30, 31),
        "src/rule.browser.tsx": "it('rule 31', () => {});\n",
        "src/rule.test.js": "  await test.each([1, 2])(`rule %i`, () => {});\n",
    }.items():
        write(repo, name, text)
        git(repo, "add", "-A")
        assert "new tests" in (said := check(repo)) and " 6 new" in said, (name, said)
        git(repo, "rm", "-qf", name)

    # One more, staged and not committed yet. What is not staged is no part of the change.
    write(repo, "src/more.test.ts", script(30, 31))
    git(repo, "add", "-A")
    write(repo, "src/more.test.ts", script(30, 35))
    write(repo, "src/app.py", "x = 1\n" * 500)
    over = check(repo)
    git(repo, "checkout", "-q", "--", ".")
    assert over.startswith("warning: ") and "6 new tests, over the budget of 5 for a small change" in over
    pull = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "pull_request", "GITHUB_BASE_REF": "develop"}
    assert check(repo, **pull).startswith("::warning::")
    for several in ("merge_group", "push"):
        assert "no budget applies" in check(repo, **pull | {"GITHUB_EVENT_NAME": several})

    release = pull | {"GITHUB_BASE_REF": "main"}
    assert "a release is not one change" in check(repo, **release)

    # What a tool writes, and the tests' own lines, make no change longer.
    write(repo, "uv.lock", "x = 1\n" * 500)
    write(repo, "sdk/python/src/ops_ai/_generated/agents.py", "x = 1\n" * 500)
    write(repo, "tests/test_notes.py", "# a note\n" * 500)
    write(repo, "src/notes.test.ts", "// a note\n" * 500)
    git(repo, "add", "-A")
    assert "over the budget of 5 for a small change" in check(repo)

    # A longer change has a larger budget: from 100 lines, and over 400. The change holds one line outside its tests.
    for lines, said in {
        98: "over the budget of 5 for a small change",
        99: "new tests: 6, budget: 10 for a medium change",
        399: "new tests: 6, budget: 10 for a medium change",
        400: "new tests: 6, budget: 15 for a large change",
    }.items():
        write(repo, "src/long.py", "x = 1\n" * lines)
        git(repo, "add", "-A")
        assert said in check(repo), lines

    # A file Python cannot walk hides no other file's tests, and a start git does not know is said and stops nothing.
    write(repo, "tests/test_deep.py", "def test_deep():\n    x = " + " + ".join(["1"] * 5000) + "\n")
    git(repo, "add", "-A")
    assert "new tests: 6" in check(repo)
    assert "cannot be read" in check(repo, base="0" * 39 + "1")
    assert "cannot be read" in check(tmp_path / "nowhere")
    assert "cannot be read" in check(repo, PATH="/nowhere"), "a machine without bash"
    git(repo, "rm", "-qf", "tests/test_deep.py")

    # A shallow copy without develop cannot tell which tests are new, and says so.
    git(repo, "commit", "-qm", "x")
    git(tmp_path, "clone", "-q", "--depth", "1", f"file://{repo}", "shallow")
    git(tmp_path / "shallow", "remote", "remove", "origin")
    assert "not counted, no base to compare with" in check(tmp_path / "shallow")


@pytest.mark.parametrize(
    "text",
    ["""'test("' + chr(92) * 200_000""", """('/* ' + chr(10)) * 200_000 + 'test("a", f)'"""],
    ids=["a title", "a comment"],
)
def test_a_title_or_a_comment_that_never_ends_is_read_at_once(text: str) -> None:
    """Many backslashes without a closing quote, and many `/*` without a `*/`, as a file cut short in the middle has."""
    read = f"import check_test_budget as c; assert len(c.script_tests({text})) == 1"
    done = subprocess.run(
        [sys.executable, "-c", read], cwd=ROOT / "scripts", capture_output=True, timeout=5, check=False
    )
    assert done.returncode == 0, done.stderr
