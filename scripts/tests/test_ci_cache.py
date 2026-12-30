"""The result cache by input hash (scripts/ci_cache.py), one case per way it could replay a wrong pass: a change to any
file a job might read must miss (the hash covers the whole tree but the few paths declared unread), a job that reads a
setting it did not declare must fail instead of replaying, a stored failure must never replay as a pass, and only CI on
develop or in the merge queue may store a result. The wiring adds four more: a changed input of any kind (a file, a
recipe file, the job's part) must miss, an undeclared setting must leave the job running with no key, a red result must
never reach the store, and a pull request must neither store nor read anything but develop's entries."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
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
# A file under each path the cache declares no job reads: the guide, the docs site's content and the change entries.
UNREAD = ("docs/guide/plugins.md", "apps/docs/src/content/a.mdx", "changelog/x.json")


def workspace(base: Path) -> Path:
    """Three members: b depends on a, c depends on nothing. The tree is a folder of `base`, so a result store kept
    in `base` is outside it, as the runner's temp folder is outside the checkout."""
    root = base / "tree"
    root.mkdir()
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


def test_a_member_reading_a_path_declared_unread_is_named_so_the_declaration_cannot_go_stale(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    assert ci_cache.reads_of_unread_paths("packages/b", root) == []
    # A mention in prose is no read: the plugin SDK's docstring names docs/guide/plugins.md.
    (root / "packages/a/src/a.py").write_text('"""The guide is docs/guide/plugins.md."""\n', encoding="utf-8")
    assert ci_cache.reads_of_unread_paths("packages/b", root) == []
    # Nor is a web address of the docs site, which has the same folder names.
    (root / "packages/a/src/a.py").write_text('SITE = "https://docs.example.com/docs/guide/x"\n', encoding="utf-8")
    assert ci_cache.reads_of_unread_paths("packages/b", root) == []
    (root / "packages/c/tests/test_c.py").write_text(
        "from pathlib import Path\n"
        "GUIDE = Path(__file__).parents[3] / 'docs' / 'guide' / 'x.md'\n"
        "ENTRIES = Path('changelog/a.json')\n"
        "SITE = open('../../apps/docs/package.json')\n"
        "BOTH = ('https://docs.example.com/docs/guide', 'docs/guide/y.md')\n",
        encoding="utf-8",
    )
    assert ci_cache.reads_of_unread_paths("packages/c", root) == [
        "packages/c/tests/test_c.py:2 reads docs/guide",
        "packages/c/tests/test_c.py:3 reads changelog",
        "packages/c/tests/test_c.py:4 reads apps/docs",
        "packages/c/tests/test_c.py:5 reads docs/guide",
    ]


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


def service_workspace(base: Path) -> Path:
    """packages/lib, one-service (needs it), two-service (needs nothing) and the files a job's recipe reads, in a
    folder of `base` so that a result store kept in `base` is outside the tree."""
    root = base / "tree"
    root.mkdir()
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
    # The recipe, then what a suite reads from the tree outside its member (tools-service reads builtin-plugins and
    # docs/usecases/lib, every service job starts its containers from deploy/compose), then what no job reads.
    reads = ("make/python.mk", ".github/workflows/ci.yml", "scripts/test_shard.py")
    reads += ("builtin-plugins/README.md", "deploy/compose/compose.yaml", "docs/usecases/lib/agent_save.mjs")
    for path in (*reads, *UNREAD):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("text 1\n", encoding="utf-8")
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
    # Every file of the tree but the declared unread ones: what the job imports, how it runs, what its suites read from
    # outside the member (builtin-plugins, deploy/compose, docs/usecases/lib), and a service it does not depend on.
    changed = ("packages/lib/src/mod.py", "make/python.mk", ".github/workflows/ci.yml", "scripts/test_shard.py")
    changed += ("builtin-plugins/README.md", "deploy/compose/compose.yaml", "docs/usecases/lib/agent_save.mjs")
    changed += ("services/two-service/src/mod.py", "uv.lock")
    for path in changed:
        before = (root / path).read_text(encoding="utf-8")
        (root / path).write_text(before + "# changed\n", encoding="utf-8")
        missed = ci_cache.plan_jobs(SHARDS[:1], {}, store, root, PULL_REQUEST)[0]
        (root / path).write_text(before, encoding="utf-8")
        assert not missed.reuse, f"a change to {path} replayed the stored result"
        assert ci_cache.plan_jobs(SHARDS[:1], {}, store, root, PULL_REQUEST)[0].reuse, "restoring it hits again"


def test_a_change_under_a_path_no_job_reads_still_hits_so_a_guide_edit_does_not_rerun_every_suite(
    tmp_path: Path,
) -> None:
    root = service_workspace(tmp_path)
    store = ci_cache.DirStore(tmp_path / "store")
    first = ci_cache.plan_jobs(SHARDS[:1], {}, None, root, {})[0]
    ci_cache.record(store, first.key, "success", DEVELOP_PUSH)
    for path in UNREAD:
        (root / path).write_text("text 2\n", encoding="utf-8")
        assert ci_cache.plan_jobs(SHARDS[:1], {}, store, root, PULL_REQUEST)[0].reuse, f"{path} is declared unread"
    (root / "docs/guide/new.md").write_text("a new page\n", encoding="utf-8")
    assert ci_cache.plan_jobs(SHARDS[:1], {}, store, root, PULL_REQUEST)[0].reuse, "a new file under it too"
    (root / "docs/architecture").mkdir()
    (root / "docs/architecture/delivery.md").write_text("page\n", encoding="utf-8")
    assert not ci_cache.plan_jobs(SHARDS[:1], {}, store, root, PULL_REQUEST)[0].reuse, "other docs may be read"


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
    caches = [
        {"key": "ci-result-mine", "ref": "refs/pull/9/merge", "created_at": MADE},
        {"key": "ci-result-develops", "ref": "refs/heads/develop", "created_at": MADE},
    ]
    store = ci_cache.ActionsCacheStore("o/r", github(caches, [ci_run("push", "develop")], asked))
    assert store.get("ci-result-mine") is None, "an entry a pull request made is not develop's"
    assert store.get("ci-result-develops") == {
        "conclusion": "success",
        "run": "7001",
        "url": RUN_URL,
        "source": "develop",
    }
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


@pytest.mark.parametrize(
    "body",
    ['{"actions_caches": null}', '{"actions_caches": "none"}', '{"total_count": 0}', "[]", "not json at all"],
    ids=["a null list", "a string", "no list", "a bare list", "no JSON"],
)
def test_a_cache_list_that_is_not_the_expected_json_runs_the_job_and_says_so(tmp_path: Path, body: str) -> None:
    store = ci_cache.ActionsCacheStore("o/r", lambda args: body)
    [job] = ci_cache.plan_jobs(SHARDS[:1], {}, store, service_workspace(tmp_path), DEVELOP_PUSH)
    assert not job.reuse and job.key, "the job runs and still stores its result"
    assert "the cache could not be asked" in job.reason, job.reason


RUN_URL = "https://github.com/o/r/actions/runs/7001"
MADE = "2026-12-22T01:20:00Z"  # inside the run that ci_run makes: 01:00 to 01:30
QUEUE_BRANCH = "gh-readonly-queue/develop/pr-5-abc"
QUEUE_REF = f"refs/heads/{QUEUE_BRANCH}"


def github(
    caches: list[dict[str, str]], runs: list[dict[str, Any]], asked: list[list[str]] | None = None
) -> Callable[[list[str]], str]:
    """A `gh api` stand-in: the Actions cache list answers with `caches` and the CI workflow's run list with `runs`,
    whatever filters the call names, so what the store keeps of them is its own check."""

    def gh(args: list[str]) -> str:
        if asked is not None:
            asked.append(args)
        endpoint = next(a for a in args if a.startswith("repos/o/r/"))
        if endpoint == "repos/o/r/actions/caches":
            return json.dumps({"actions_caches": caches})
        if endpoint == "repos/o/r/actions/workflows/ci.yml/runs":
            return json.dumps({"workflow_runs": runs})
        raise AssertionError(f"unexpected endpoint {endpoint}")

    return gh


def ci_run(event: str, branch: str, **over: str) -> dict[str, Any]:
    return {
        "id": 7001,
        "html_url": RUN_URL,
        "event": event,
        "head_branch": branch,
        "status": "completed",
        "conclusion": "success",
        "created_at": "2026-12-22T01:00:00Z",
        "updated_at": "2026-12-22T01:30:00Z",
        **over,
    }


@pytest.mark.parametrize(
    ("ref", "runs", "source"),
    [
        ("refs/heads/develop", [ci_run("push", "develop")], "develop"),
        (QUEUE_REF, [ci_run("merge_group", QUEUE_BRANCH)], "queue"),
        (QUEUE_REF, [ci_run("push", QUEUE_BRANCH)], None),
        (QUEUE_REF, [ci_run("merge_group", QUEUE_BRANCH, conclusion="failure")], None),
        (QUEUE_REF, [ci_run("merge_group", "gh-readonly-queue/develop/pr-6-def")], None),
        (QUEUE_REF, [ci_run("merge_group", QUEUE_BRANCH, updated_at="2026-12-22T01:10:00Z")], None),
        (QUEUE_REF, [], None),
    ],
    ids=[
        "develop's own push",
        "a merge queue run",
        "a branch pushed by a person under the queue's prefix",
        "a queue run that failed",
        "a queue run of another ref",
        "a run that ended before the entry was made",
        "no run at all",
    ],
)
def test_an_entry_is_reused_only_when_a_successful_gate_run_made_it(
    ref: str, runs: list[dict[str, Any]], source: str | None
) -> None:
    """A ref name proves nothing: anyone with write access can push gh-readonly-queue/... and save an entry from a
    workflow of their own. The entry counts when the CI workflow's run on that ref is a successful merge_group run (or a
    push to develop) that was running when the entry was made."""
    caches = [{"key": "ci-result-k", "ref": ref, "created_at": MADE}]
    got = ci_cache.ActionsCacheStore("o/r", github(caches, runs), queue_entries=True).get("ci-result-k")
    expected = {"conclusion": "success", "run": "7001", "url": RUN_URL, "source": source}
    assert got == (expected if source else None)


def test_a_reused_job_carries_the_run_that_stored_its_result_and_where_it_came_from(tmp_path: Path) -> None:
    root = service_workspace(tmp_path)
    key = ci_cache.plan_jobs(SHARDS[:1], {}, None, root, {})[0].key
    caches = [{"key": key, "ref": QUEUE_REF, "created_at": MADE}]
    store = ci_cache.ActionsCacheStore("o/r", github(caches, [ci_run("merge_group", QUEUE_BRANCH)]), queue_entries=True)
    [job] = ci_cache.plan_jobs(SHARDS[:1], {}, store, root, DEVELOP_PUSH)
    assert (job.reuse, job.url, job.source) == (True, RUN_URL, "queue")


def test_a_list_of_runs_that_cannot_be_read_runs_the_job_and_says_so(tmp_path: Path) -> None:
    root = service_workspace(tmp_path)
    key = ci_cache.plan_jobs(SHARDS[:1], {}, None, root, {})[0].key

    def gh(args: list[str]) -> str:
        if any(a.endswith("/actions/caches") for a in args):
            return json.dumps({"actions_caches": [{"key": key, "ref": QUEUE_REF, "created_at": MADE}]})
        raise ci_cache.StoreUnavailable("API rate limit exceeded")

    [job] = ci_cache.plan_jobs(SHARDS[:1], {}, ci_cache.ActionsCacheStore("o/r", gh, True), root, DEVELOP_PUSH)
    assert not job.reuse and job.key, "the job runs and still stores its result"
    assert "API rate limit exceeded" in job.reason, job.reason
