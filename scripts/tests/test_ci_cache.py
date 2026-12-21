"""The result cache by input hash (scripts/ci_cache.py), one case per way it could replay a wrong pass: a change in one
package must reach every member that depends on it and no other, a job that reads a setting it did not declare must
fail instead of replaying, a stored failure must never replay as a pass, and only CI on develop or in the merge queue
may store a result."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_cache  # pyright: ignore[reportMissingImports]
from dependants import input_set  # pyright: ignore[reportMissingImports]

ROOT = Path(__file__).resolve().parents[2]
DEVELOP_PUSH = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/develop"}
QUEUE = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "merge_group"}


def workspace(root: Path) -> Path:
    """Three members: b depends on a, c depends on nothing."""
    deps = {"a": [], "b": ["pkg-a"], "c": []}
    members = ", ".join(f'"packages/{n}"' for n in deps)
    (root / "pyproject.toml").write_text(f"[tool.uv.workspace]\nmembers = [{members}]\n", encoding="utf-8")
    (root / "uv.lock").write_text("lock 1\n", encoding="utf-8")
    for name, requires in deps.items():
        member = root / "packages" / name
        (member / "src").mkdir(parents=True)
        (member / "tests").mkdir()
        listed = ", ".join(f'"{r}"' for r in requires)
        (member / "pyproject.toml").write_text(
            f'[project]\nname = "pkg-{name}"\ndependencies = [{listed}]\n', encoding="utf-8"
        )
        (member / "src" / f"{name}.py").write_text(f"VALUE = '{name}'\n", encoding="utf-8")
        (member / "tests" / f"test_{name}.py").write_text("def test_it() -> None: ...\n", encoding="utf-8")
    return root


def hashes(root: Path) -> dict[str, str]:
    return {n: ci_cache.input_hash(f"packages/{n}", [], root, {}) for n in ("a", "b", "c")}


def test_a_change_in_one_package_changes_every_member_that_depends_on_it_and_no_other(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    before = hashes(root)
    (root / "packages/a/src/a.py").write_text("VALUE = 'changed'\n", encoding="utf-8")
    after = hashes(root)
    assert [n for n in before if before[n] != after[n]] == ["a", "b"]
    before = after
    (root / "packages/c/tests/test_c.py").write_text("def test_it() -> None: assert True\n", encoding="utf-8")
    after = hashes(root)
    assert [n for n in before if before[n] != after[n]] == ["c"], "a member's own tests are among its inputs"
    (root / "uv.lock").write_text("lock 2\n", encoding="utf-8")
    assert all(hashes(root)[n] != after[n] for n in after), "the lock file is an input of every job"


def test_a_job_reading_a_setting_it_did_not_declare_fails_instead_of_replaying(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    store = ci_cache.DirStore(tmp_path / "store")
    key = ci_cache.decide("packages/b", ["OPS_MODE"], store, root, {"OPS_MODE": "a"}).key
    ci_cache.record(store, key, "success", DEVELOP_PUSH)
    assert ci_cache.decide("packages/b", ["OPS_MODE"], store, root, {"OPS_MODE": "a"}).reuse
    other = ci_cache.decide("packages/b", ["OPS_MODE"], store, root, {"OPS_MODE": "b"})
    assert not other.reuse, "a declared setting's value is part of the hash"
    (root / "packages/a/src/a.py").write_text("import os\nTOKEN = os.environ['OPS_NEW_SETTING']\n", encoding="utf-8")
    with pytest.raises(ci_cache.UndeclaredSetting, match="OPS_NEW_SETTING"):
        ci_cache.decide("packages/b", ["OPS_MODE"], store, root, {"OPS_MODE": "a"})


def test_a_stored_failure_is_never_replayed_as_a_pass(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    store = ci_cache.DirStore(tmp_path / "store")
    key = ci_cache.decide("packages/c", [], store, root, {}).key
    ci_cache.record(store, key, "failure", DEVELOP_PUSH)
    assert not ci_cache.decide("packages/c", [], store, root, {}).reuse
    ci_cache.record(store, key, "success", DEVELOP_PUSH)
    assert ci_cache.decide("packages/c", [], store, root, {}).reuse


@pytest.mark.parametrize(
    ("env", "allowed"),
    [
        ({}, False),
        ({"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "pull_request"}, False),
        ({"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/feat/x"}, False),
        (DEVELOP_PUSH, True),
        (QUEUE, True),
    ],
    ids=["a laptop", "a pull request run", "a push to a feature branch", "a develop push", "a queue run"],
)
def test_only_ci_on_develop_or_in_the_queue_stores_a_result(tmp_path: Path, env: dict[str, str], allowed: bool) -> None:
    store = ci_cache.DirStore(tmp_path / "store")
    if allowed:
        ci_cache.record(store, "ci-result-k", "success", env)
        assert store.get("ci-result-k") == {"conclusion": "success"}
    else:
        with pytest.raises(ci_cache.NotCI):
            ci_cache.record(store, "ci-result-k", "success", env)
        assert store.get("ci-result-k") is None


def test_the_input_set_of_a_member_is_itself_its_dependencies_and_the_root_files(tmp_path: Path) -> None:
    assert input_set("packages/b", workspace(tmp_path)) == ["packages/a", "packages/b", "pyproject.toml", "uv.lock"]
    out = subprocess.run(
        [sys.executable, "scripts/dependants.py", "--hash", "services/agents-service"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert {"services/agents-service", "packages/ops_engine", "uv.lock"} <= set(out)
