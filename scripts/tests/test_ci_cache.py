"""The result cache by input hash (scripts/ci_cache.py), one case per way it could replay a wrong pass: a change in one
package must reach every member that depends on it and no other, a job that reads a setting it did not declare must
fail instead of replaying, a stored failure must never replay as a pass, and only CI on develop or in the merge queue
may store a result. The wiring adds four more: a changed input of any kind (a file, a recipe file, the job's part) must
miss, an undeclared setting must leave the job running with no key, a red result must never reach the store, and a pull
request must neither store nor read anything but develop's entries."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_cache  # pyright: ignore[reportMissingImports]
from dependants import input_set  # pyright: ignore[reportMissingImports]

ROOT = Path(__file__).resolve().parents[2]
DEVELOP_PUSH = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/develop"}
QUEUE = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "merge_group"}
PULL_REQUEST = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "pull_request"}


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
    store.put(
        key, {"conclusion": "failure"}
    )  # `record` refuses a failure; a file planted in the folder must not replay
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


def service_workspace(root: Path) -> Path:
    """packages/lib, one-service (needs it), two-service (needs nothing) and the files a job's recipe reads."""
    deps = {"packages/lib": [], "services/one-service": ["pkg-lib"], "services/two-service": []}
    members = ", ".join(f'"{d}"' for d in deps)
    (root / "pyproject.toml").write_text(f"[tool.uv.workspace]\nmembers = [{members}]\n", encoding="utf-8")
    (root / "uv.lock").write_text("lock 1\n", encoding="utf-8")
    for directory, requires in deps.items():
        member = root / directory
        name = directory.split("/")[1]
        (member / "src").mkdir(parents=True)
        listed = ", ".join(f'"{r}"' for r in requires)
        (member / "pyproject.toml").write_text(
            f'[project]\nname = "pkg-{name}"\ndependencies = [{listed}]\n', encoding="utf-8"
        )
        (member / "src" / "mod.py").write_text(f"VALUE = '{name}'\n", encoding="utf-8")
    for recipe in ("make/python.mk", ".github/workflows/ci.yml", "scripts/test_shard.py"):
        (root / recipe).parent.mkdir(parents=True, exist_ok=True)
        (root / recipe).write_text("recipe 1\n", encoding="utf-8")
    return root


SHARDS = [{"service": "one-service", "part": "test 1/2"}, {"service": "one-service", "part": "test 2/2"}]


def test_a_changed_input_misses_the_cache_whether_a_file_a_recipe_file_or_the_job_part(tmp_path: Path) -> None:
    root = service_workspace(tmp_path)
    store = ci_cache.DirStore(tmp_path / "store")
    first = ci_cache.plan_jobs(SHARDS, {}, None, root, {})
    assert [j.reuse for j in first] == [False, False]
    assert first[0].key != first[1].key, "two parts of one service must not share one stored result"
    ci_cache.record(store, first[0].key, "success", DEVELOP_PUSH)
    assert [j.reuse for j in ci_cache.plan_jobs(SHARDS, {}, store, root, PULL_REQUEST)] == [True, False]
    # What a run of the job reads outside the member: the library it imports, and the files that say how it runs.
    for path in ("packages/lib/src/mod.py", "make/python.mk", ".github/workflows/ci.yml", "scripts/test_shard.py"):
        before = (root / path).read_text(encoding="utf-8")
        (root / path).write_text(before + "# changed\n", encoding="utf-8")
        missed = ci_cache.plan_jobs(SHARDS[:1], {}, store, root, PULL_REQUEST)[0]
        (root / path).write_text(before, encoding="utf-8")
        assert not missed.reuse, f"a change to {path} replayed the stored result"
        assert ci_cache.plan_jobs(SHARDS[:1], {}, store, root, PULL_REQUEST)[0].reuse, "restoring it hits again"


def test_a_job_reading_an_undeclared_setting_runs_with_no_key_and_names_the_setting(tmp_path: Path) -> None:
    root = service_workspace(tmp_path)
    (root / "packages/lib/src/mod.py").write_text(
        "import os\nTOKEN = os.environ['OPS_NEW_SETTING']\n", encoding="utf-8"
    )
    job = {"service": "one-service", "part": "verify"}
    [refused] = ci_cache.plan_jobs([job], {}, None, root, {})
    assert (refused.reuse, refused.key) == (False, ""), "no key means nothing is recorded for it either"
    assert "OPS_NEW_SETTING" in refused.reason
    [declared] = ci_cache.plan_jobs([job], {"services/one-service": ["OPS_NEW_SETTING"]}, None, root, {})
    assert declared.key.startswith("ci-result-one-service-verify-") and declared.reason == ""


def test_every_service_declares_every_setting_it_reads() -> None:
    out = subprocess.run(
        [sys.executable, "scripts/ci_cache.py", "check"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert out.returncode == 0, out.stdout + out.stderr


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", ""])
def test_a_red_result_is_never_stored_so_it_can_neither_replay_nor_block_the_green_one(
    tmp_path: Path, conclusion: str
) -> None:
    store = ci_cache.DirStore(tmp_path / "store")
    with pytest.raises(Exception, match="success"):
        ci_cache.record(store, "ci-result-k", conclusion, DEVELOP_PUSH)
    assert store.get("ci-result-k") is None
    ci_cache.record(store, "ci-result-k", "success", DEVELOP_PUSH)
    assert store.get("ci-result-k") == {"conclusion": "success"}


def _steps_that_store() -> list[tuple[str, dict[str, Any]]]:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    return [
        (name, step)
        for name, body in jobs.items()
        for step in body.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/cache/save")
        or "ci_cache.py record" in str(step.get("run", ""))
    ]


def test_no_step_of_ci_yml_stores_a_result_on_a_pull_request_or_after_a_red_step() -> None:
    steps = _steps_that_store()
    assert {s.get("uses", "").split("@")[0] for _, s in steps} >= {"actions/cache/save"}, "ci.yml saves no result"
    assert any("ci_cache.py record" in str(s.get("run", "")) for _, s in steps), "ci.yml records no result"
    for job, step in steps:
        where = f"{job}: {step.get('name') or step.get('uses')}"
        cond = str(step.get("if", ""))
        assert "success()" in cond, f"{where} can run after a red step"
        assert "pull_request" not in cond, f"{where} can run on a pull request"
        assert "merge_group" in cond and "refs/heads/develop" in cond, (
            f"{where} is not limited to the queue and develop"
        )


def test_a_pull_request_reads_only_develops_entries_and_a_release_or_ci_full_run_reads_nothing(tmp_path: Path) -> None:
    asked: list[list[str]] = []

    def gh(args: list[str]) -> str:
        asked.append(args)
        return json.dumps(
            {
                "actions_caches": [
                    {"key": "ci-result-mine", "ref": "refs/pull/9/merge"},
                    {"key": "ci-result-develops", "ref": "refs/heads/develop"},
                ]
            }
        )

    store = ci_cache.ActionsCacheStore("o/r", gh)
    assert store.get("ci-result-mine") is None, "an entry a pull request made is not develop's"
    assert store.get("ci-result-develops") == {"conclusion": "success"}
    assert "ref=refs/heads/develop" in asked[0]
    with pytest.raises(ci_cache.NotCI):
        store.put("ci-result-x", {"conclusion": "success"})
    root = service_workspace(tmp_path)
    key = ci_cache.plan_jobs(SHARDS[:1], {}, None, root, {})[0].key
    held = ci_cache.DirStore(tmp_path / "store")
    ci_cache.record(held, key, "success", DEVELOP_PUSH)
    release = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/rc/1.0.0"}
    for env in (release, {**PULL_REQUEST, "CI_FULL": "true"}):
        assert not ci_cache.plan_jobs(SHARDS[:1], {}, held, root, env)[0].reuse, f"{env['GITHUB_EVENT_NAME']} read"
