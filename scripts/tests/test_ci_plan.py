"""ci.yml's plan (scripts/ci-plan.sh), by failure mode: a full plan leaves out a suite `make verify` runs, so a pull
request goes green on a red suite; a long suite is not split, so the run waits on it; a narrow change runs the repo
job meant for a full plan, or a documents-only change runs code jobs; [ci full] does not run everything; the one
required check, ci-ok, misses a job or passes when a job failed or was cancelled."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_cache  # pyright: ignore[reportMissingImports]
import ci_local
import test_shard

ROOT = Path(__file__).resolve().parents[2]
# Run under `make python-verify VERIFY_POOL=...` (ci.yml's repo job), the inner make would inherit that override
# through MAKEFLAGS and print the job's pool, not the full one the plan is built from.
CLEAN_MAKE_ENV = {k: v for k, v in os.environ.items() if k not in ("MAKEFLAGS", "MFLAGS", "MAKELEVEL")}


# clock is 'false' only on a push to develop that planned nothing (scripts/ci_clock.py; test_ci_clock.py).
CI_OK_IF = "always() && github.event.pull_request.draft != true && needs.plan.outputs.clock != 'false'"


class PlanOutput(dict[str, str]):
    """The key=value lines ci-plan.sh prints, and in `stderr` its notices and warnings (the plan job's log)."""

    stderr: str = ""


def plan(
    tmp_path: Path,
    *changed: str,
    ref: str = "",
    full: str = "",
    event: str = "",
    trivial: str = "",
    extra_env: dict[str, str] | None = None,
) -> PlanOutput:
    listed = tmp_path / "changed.txt"
    listed.write_text("\n".join(changed) + "\n", encoding="utf-8")
    out = subprocess.run(
        ["bash", "scripts/ci-plan.sh", str(listed)],
        cwd=ROOT,
        env={
            **CLEAN_MAKE_ENV,
            "GITHUB_REF": ref,
            "CI_FULL": full,
            "GITHUB_EVENT_NAME": event,
            "CI_TRIVIAL": trivial,
            **(extra_env or {}),
        },
        capture_output=True,
        text=True,
        check=True,
    )
    printed = PlanOutput(line.split("=", 1) for line in out.stdout.splitlines() if "=" in line)
    printed.stderr = out.stderr
    return printed


def verify_pool() -> set[str]:
    out = subprocess.run(
        ["make", "-s", "-f", "make/python.mk", "-f", "/dev/stdin", "print-pool"],
        cwd=ROOT,
        env=CLEAN_MAKE_ENV,
        input="print-pool: ; @echo $(VERIFY_POOL)\n",
        capture_output=True,
        text=True,
        check=True,
    )
    return set(out.stdout.split())


def test_a_full_plan_runs_every_suite_make_verify_runs(tmp_path: Path) -> None:
    p = plan(tmp_path, "make/env.mk")
    assert p["full"] == "true", p
    jobs = json.loads(p["service_jobs"])
    services = {f"pool-{svc.removesuffix('-service')}" for j in jobs for svc in j["service"].split()}
    assert services | set(p["repo_pool"].split()) == verify_pool(), p
    assert (p["console"], p["docs"]) == ("true", "true"), p


def test_the_long_suites_run_as_shards_beside_their_checks(tmp_path: Path) -> None:
    jobs = json.loads(plan(tmp_path, "make/env.mk")["service_jobs"])
    for service in ("agents-service", "tools-service", "kb-service", "platform-service"):
        n = test_shard.parts(ROOT / "services" / service / "tests")
        parts = sorted(j["part"] for j in jobs if j["service"] == service)
        assert n > 1 and parts == sorted(["checks", *(f"test {i}/{n}" for i in range(1, n + 1))]), (service, parts)
    # The checks part runs `make checks`, which verify must include so neither runs less than the other.
    for service in {j["service"] for j in jobs if j["part"] == "checks"}:
        makefile = (ROOT / "services" / service / "Makefile").read_text()
        assert re.search(r"^checks:", makefile, re.M) and re.search(r"^verify: checks\b", makefile, re.M), service
    # The short verifies share one job, which names each service; the long ones keep their own.
    verify = [j["service"] for j in jobs if j["part"] == "verify"]
    assert {"files-service", "models-service", "runner-service"} in [set(v.split()) for v in verify]
    assert "documents-service" in verify, verify
    # platform-service's SQL Server tests run as three jobs, each with its own server; every other unit stays one.
    mssql = json.loads(plan(tmp_path, "make/env.mk")["mssql_jobs"])
    assert [e.get("shard") for e in mssql if e["unit"] == "platform-service"] == ["1/3", "2/3", "3/3"], mssql
    assert [e for e in mssql if e["unit"] != "platform-service" and "shard" in e] == [], mssql
    # A matrix key an entry does not set is empty, as on GitHub, so a local run of an unsharded unit still works.
    assert ci_local.substitute("${{ matrix.unit }}/${{ matrix.shard }}", {"unit": "packages"}) == "packages/"


def test_a_service_change_runs_that_service_and_no_repo_job(tmp_path: Path) -> None:
    p = plan(tmp_path, "services/documents-service/src/ops_documents/app.py")
    assert (p["full"], p["repo_pool"]) == ("false", ""), p
    jobs = [{"service": "documents-service", "part": "verify"}, {"service": "mono", "part": "verify"}]
    assert json.loads(p["service_jobs"]) == jobs, p


def test_a_documents_only_change_runs_only_the_docs_job_and_a_service_change_runs_sql_server(tmp_path: Path) -> None:
    p = plan(tmp_path, "docs/guide/plugins.md", "README.md")
    picked = (p["code"], p["mssql"], p["console"], p["scripts"], p["service_jobs"], p["packages"], p["docs"])
    assert picked == ("false", "false", "false", "false", "[]", "[]", "true"), p
    assert plan(tmp_path, "services/kb-service/src/ops_kb/app.py")["mssql"] == "true"
    assert plan(tmp_path, "apps/console/src/app.tsx")["mssql"] == "false"


def test_a_use_case_script_or_the_use_case_runner_is_code_not_a_document(tmp_path: Path) -> None:
    for path in ("docs/usecases/lib/usecase_harness.py", "docs/usecases/kb-service/scripts/test-uc-1-api.mjs"):
        p = plan(tmp_path, path)
        assert (p["code"], p["docs"]) == ("true", "true"), (path, p)
    assert plan(tmp_path, "packages/usecase-runner/src/harness.ts")["console"] == "true"
    assert plan(tmp_path, "docs/usecases/kb-service/a-file-is-found.md")["code"] == "false"


def test_a_change_to_the_masker_alone_runs_the_console_job_that_reads_its_tokens(tmp_path: Path) -> None:
    # The console's masked-values test reads ops_pii's PLACEHOLDERS from source, so a token added there with no word in
    # the console fails only in that job.
    assert plan(tmp_path, "packages/ops_pii/src/ops_pii/__init__.py")["console"] == "true"
    assert plan(tmp_path, "packages/ops_identity/src/ops_identity/fastapi.py")["console"] == "false"


def test_ci_full_runs_every_job_whatever_changed(tmp_path: Path) -> None:
    p = plan(tmp_path, "docs/guide/plugins.md", full="true")
    assert (p["full"], p["code"], p["mssql"], p["console"]) == ("true", "true", "true", "true"), p


def test_a_release_or_hotfix_branch_runs_every_job_whatever_changed(tmp_path: Path) -> None:
    for ref in ("refs/heads/rc/1.2.0", "refs/heads/hotfix/1.2.1"):
        p = plan(tmp_path, "docs/deploy/release.md", ref=ref)
        assert (p["full"], p["release"], p["console"], p["docs"]) == ("true", "true", "true", "true"), p
        assert {j["service"] for j in json.loads(p["service_jobs"])} >= {"agents-service", "kb-service"}, p
    assert plan(tmp_path, "docs/deploy/release.md", ref="refs/heads/develop")["release"] == "false"


def _ci_job(name: str) -> dict[str, Any]:
    jobs: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    return jobs[name]


def _ci_ok() -> tuple[dict[str, Any], set[str]]:
    jobs: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    # A job that needs ci-ok (the staging deploy) runs after the gate, so the gate cannot wait for it.
    after = {name for name, j in jobs.items() if "ci-ok" in (j.get("needs") or [])}
    # release-gate is its own required check on a release pull request into main and waits for the push run.
    return jobs["ci-ok"], set(jobs) - {"ci-ok", "release-gate"} - after


def _gate(needs: dict[str, str]) -> int:
    script = _ci_ok()[0]["steps"][-1]["run"]
    env = {"NEEDS": json.dumps({k: {"result": v} for k, v in needs.items()}, indent=2), "PATH": os.environ["PATH"]}
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, check=False).returncode


def test_one_check_named_ci_ok_waits_for_every_other_job_whatever_they_did() -> None:
    job, others = _ci_ok()
    # Runs whatever the other jobs did, except for a draft, which has no job to judge (its conclusion is `skipped`).
    assert (job.get("name"), job.get("if")) == ("ci-ok", CI_OK_IF), job
    assert set(job["needs"]) == others, set(job["needs"]) ^ others


def test_ci_ok_fails_on_a_failed_or_cancelled_job_and_passes_a_skipped_one() -> None:
    assert _gate({"plan": "success", "checks": "skipped", "repo": "success"}) == 0
    assert _gate({"plan": "success", "checks": "failure"}) == 1
    assert _gate({"plan": "success", "console": "cancelled"}) == 1


def _plan_step() -> dict[str, Any]:
    steps = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["plan"]["steps"]
    return next(s for s in steps if s.get("id") == "plan")


def test_a_push_run_has_its_own_concurrency_group_so_a_queued_push_is_not_dropped() -> None:
    conc = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["concurrency"]
    # One group per ref keeps one pending run and drops the rest, even with cancel-in-progress off.
    assert "github.sha" in conc["group"] and "github.ref" not in conc["group"], conc
    assert "pull_request" in str(conc["cancel-in-progress"]) and "push" not in str(conc["cancel-in-progress"]), conc


def test_a_merge_queue_run_is_planned_like_a_pull_request_from_the_queue_base() -> None:
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    # PyYAML reads the key `on` as True.
    assert "merge_group" in ci[True], ci[True]
    assert "github.event.merge_group.base_sha" in ci["env"]["BASE_SHA"], ci["env"]["BASE_SHA"]
    # The last-green plan belongs to a push only; a queue run taking it would be planned from an old commit.
    assert 'GITHUB_EVENT_NAME" = push' in _plan_step()["run"]
    # ci-ok runs on every run but a draft's (a queue run has no pull request) and waits on every job, so it reports on
    # the queue's run.
    assert ci["jobs"]["ci-ok"]["if"].startswith("always()") and "plan" in ci["jobs"]["ci-ok"]["needs"]


def test_the_plan_of_a_main_push_starts_from_the_last_green_commit_not_the_event_before() -> None:
    run = _plan_step()["run"]
    assert "ci-last-green.sh" in run and "CI_FULL=true" in run, run
    # A develop push is a full plan or none whatever its base, so the workflow looks up no base for it.
    assert '"$GITHUB_REF" = refs/heads/main' in run and "branch=develop" not in run, run


def test_every_output_key_the_plan_writes_or_a_job_reads_is_declared_on_the_plan_job(tmp_path: Path) -> None:
    """`_runs` judges a job's `if:` against ci-plan.sh's printout, so an output the plan job leaves undeclared still
    passes there; on GitHub the jobs reading it skip on every event, and ci-ok counts a skip as passed."""
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    declared: dict[str, str] = yaml.safe_load(text)["jobs"]["plan"]["outputs"]
    # The ci-plan.sh keys come from its full plan and from its trivial early exit, which prints its own list.
    keys = {
        *plan(tmp_path, "make/env.mk"),
        *plan(tmp_path, "make/env.mk", event="pull_request", trivial="true"),
        *re.findall(r'echo "(\w+)=[^"]*" >> "\$GITHUB_OUTPUT"', _plan_step()["run"]),
        *re.findall(r"needs\.plan\.outputs\.(\w+)", text),
    }
    assert keys - set(declared) == set(), keys - set(declared)
    assert {k: v for k, v in declared.items() if v != f"${{{{ steps.plan.outputs.{k} }}}}"} == {}, declared


def _repo_with_commits(tmp_path: Path, n: int) -> list[str]:
    def git(*a: str) -> str:
        return subprocess.run(["git", *a], cwd=tmp_path, capture_output=True, text=True, check=True).stdout.strip()

    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    shas = []
    for i in range(n):
        (tmp_path / "f").write_text(str(i))
        git("add", "f")
        git("commit", "-qm", str(i))
        shas.append(git("rev-parse", "HEAD"))
    return shas


def _last_green(tmp_path: Path, current: str, runs: list[dict[str, str]]) -> str:
    return subprocess.run(
        ["bash", str(ROOT / "scripts/ci-last-green.sh"), current],
        cwd=tmp_path,
        input=json.dumps({"workflow_runs": runs}),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_last_green_skips_the_current_commit_and_unknown_ones_and_is_empty_when_none(tmp_path: Path) -> None:
    c0, c1, c2 = _repo_with_commits(tmp_path, 3)
    runs = [
        {"head_sha": c2, "conclusion": "success", "created_at": "2026-11-22T03"},
        {"head_sha": "f" * 40, "conclusion": "success", "created_at": "2026-11-22T02"},
        {"head_sha": c1, "conclusion": "success", "created_at": "2026-11-22T01"},
        {"head_sha": c0, "conclusion": "success", "created_at": "2026-11-22T00"},
    ]
    assert _last_green(tmp_path, c2, runs) == c1
    assert _last_green(tmp_path, c2, []) == ""


def _runs(job: str, p: dict[str, str]) -> bool:
    """Whether ci.yml starts the job for this plan, read from the job's own `if:` (ci_local's reader)."""
    cond = ci_local.condition(yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"][job].get("if"), p)
    assert cond is not None, f"{job}'s condition reads GitHub's context, so a test cannot tell"
    return cond


def test_a_pull_request_skips_the_slow_jobs_that_the_merge_queue_and_develop_run(tmp_path: Path) -> None:
    # A change of the make files plans the full repo job, which waits for the queue and develop.
    for changed in ("services/kb-service/src/ops_kb/app.py", "make/env.mk"):
        pr = plan(tmp_path, changed, event="pull_request")
        assert (pr["heavy"], _runs("store-mssql", pr), _runs("repo", pr)) == ("false", False, False), pr
        for event in ("merge_group", "push"):
            assert plan(tmp_path, changed, event=event)["heavy"] == "true"
    # SQL Server runs on neither a pull request nor the queue, a store change included (a develop push runs it).
    for changed in (
        "services/kb-service/migrations/versions/kb_0042_x.py",
        "services/kb-service/src/ops_kb/store/rows.py",
        "packages/ops_store/src/ops_store/base.py",
        "deploy/database/tests/test_x.py",
        # deploy/database/models.py HOSTED compiles these two packages into the agents golden.
        "packages/ops_engine/src/ops_engine/store/tables.py",
        "packages/ops_checkpointer/src/ops_checkpointer/tables.py",
    ):
        pr = plan(tmp_path, changed, event="pull_request")
        queue = plan(tmp_path, changed, event="merge_group")
        assert (pr["store"], _runs("store-mssql", pr), _runs("store-mssql", queue)) == ("true", False, False), changed
        # The golden SQL Server DDL needs no server, so a pull request and the queue both run it on a store change.
        assert (_runs("golden-ddl", pr), _runs("golden-ddl", queue)) == (True, True), changed
    assert _runs("repo", plan(tmp_path, "make/env.mk", event="push"))
    # Labelled ci:full, a pull request still runs everything, SQL Server included.
    assert _runs("repo", plan(tmp_path, "make/env.mk", event="pull_request", full="true"))
    assert _runs("store-mssql", plan(tmp_path, "make/env.mk", event="pull_request", full="true"))


def test_the_queue_and_a_pull_request_plan_no_use_case_shards_and_no_sql_server_copies(tmp_path: Path) -> None:
    """The use-case shards and the SQL Server copies are the queue's heaviest jobs. A push to develop (a full plan) and
    a pull request labelled ci:full still run them; a pull request and a queue group plan neither, whatever changed,
    while the service tests, golden-ddl and the check list stay, and ci-ok passes both skipped."""
    changed = ("services/kb-service/src/ops_kb/app.py", "services/kb-service/src/ops_kb/store/rows.py")
    for event in ("merge_group", "pull_request"):
        p = plan(tmp_path, *changed, event=event)
        assert (_runs("usecases", p), _runs("store-mssql", p), p["mssql_jobs"]) == (False, False, "[]"), (event, p)
    queue = plan(tmp_path, *changed, event="merge_group")
    assert (_runs("service", queue), _runs("golden-ddl", queue), _runs("checks", queue)) == (True, True, True), queue
    develop = plan(tmp_path, *changed, ref="refs/heads/develop", event="push")
    assert (_runs("usecases", develop), _runs("store-mssql", develop)) == (True, True), develop
    labelled = plan(tmp_path, *changed, event="pull_request", full="true")
    assert (_runs("usecases", labelled), _runs("store-mssql", labelled)) == (True, True), labelled
    assert _gate({"plan": "success", "service": "success", "usecases": "skipped", "store-mssql": "skipped"}) == 0


# The jobs that read the import contracts (.importlinter), the lint-imports entry of `make checks`: the checks job and
# the repo job's checks part run the whole list. A `lint-imports` job, if one is added again, is named here so it counts
# as a second reader on the plans it runs for.
LINT_IMPORTS_JOBS = ("checks", "repo", "lint-imports")


def _lint_imports_jobs(p: dict[str, str]) -> list[str]:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    # A started repo job reads them only when its check list is planned: it can hold the SDK entry alone.
    repo = "repo checks" in _check_list_runs(p)
    return [j for j in LINT_IMPORTS_JOBS if j in jobs and (repo if j == "repo" else _runs(j, p))]


def test_every_run_that_changes_python_under_services_or_packages_reads_the_import_contracts(tmp_path: Path) -> None:
    """Covers a pull request, the merge queue and a push to develop. A push to rc/* or hotfix/* (release=true) is not
    covered: it runs both `checks` and `repo`, so it reads the contracts twice (the check list test below pins it).
    """
    # A change of make/python.mk makes a full plan that is not heavy: a pull request runs `checks` there and not `repo`
    # (heavy waits for the queue), so a new `import httpx` in documents-service meets http-clients-in-their-owners on
    # the pull request.
    renditions = "services/documents-service/src/ops_documents/renditions.py"
    for changed in (
        (renditions,),
        ("packages/ops_identity/src/ops_identity/client.py",),
        ("make/python.mk", renditions),
        ("make/env.mk", ".importlinter"),
        (renditions, "services/documents-service/openapi.json"),
    ):
        for event in ("pull_request", "merge_group", "push"):
            p = plan(tmp_path, *changed, event=event)
            # Exactly one on these plans: a narrow plan's `checks` job already runs the entry; a second repeats it.
            jobs = _lint_imports_jobs(p)
            assert len(jobs) == 1, (
                f"{event} {changed} full={p['full']} heavy={p['heavy']}: jobs reading contracts {jobs}"
            )


def _check_list_runs(p: dict[str, str]) -> list[str]:
    """The jobs of ci.yml that run `make checks` whole for this plan: the `checks` job, and the repo job's `checks`
    part (python-checks calls the list)."""
    runs = ["checks"] if _runs("checks", p) else []
    if _runs("repo", p):
        halves = [e["part"] for e in json.loads(p["repo_jobs"]) if e["part"].startswith("checks")]
        # The full run's list is its two halves, both or neither.
        assert halves in ([], ["checks 1/2", "checks 2/2"]), halves
        runs += ["repo checks"] if halves else []
    return runs


def test_a_pull_request_with_a_full_plan_runs_the_check_list_once_and_ci_ok_waits_for_it(tmp_path: Path) -> None:
    # A change of make/python.mk plans the full suite, which a pull request runs without `repo` (heavy waits for the
    # queue): neither `checks` nor `repo` ran, so `make checks` first met four findings in the merge queue.
    renditions = "services/documents-service/src/ops_documents/renditions.py"
    for event, full, expected in (
        ("pull_request", "", ["checks"]),
        ("pull_request", "true", ["repo checks"]),  # [ci full] or the ci:full label: the repo job, as in the queue
        ("merge_group", "", ["repo checks"]),
        ("push", "", ["repo checks"]),
    ):
        p = plan(tmp_path, "make/python.mk", renditions, event=event, full=full)
        assert p["full"] == "true", p
        assert _check_list_runs(p) == expected, f"{event} ci_full={full!r}: {_check_list_runs(p)}"
    # The one plan with two: a push to rc/* or hotfix/* runs `checks` through its release term and `repo` as well.
    release = plan(tmp_path, "make/python.mk", renditions, event="push", ref="refs/heads/rc/1.2.3")
    assert (release["release"], _check_list_runs(release)) == ("true", ["checks", "repo checks"]), release
    # A narrow plan keeps its one `checks` job.
    assert _check_list_runs(plan(tmp_path, renditions, event="pull_request")) == ["checks"]
    # A change of documents only runs the list too: entries read Markdown (a guide's line limit, image links), and a
    # pull request that skipped them met their first failure in the merge queue.
    for docs in ("docs/guide/plugins.md", "services/kb-service/CLAUDE.md"):
        for event in ("pull_request", "merge_group"):
            assert _check_list_runs(plan(tmp_path, docs, event=event)) == ["checks"], (docs, event)
    # ci-ok and ready wait for the job, so a red `checks` blocks the merge.
    assert "checks" in _ci_ok()[0]["needs"]
    assert "checks" in _ci_job("ready")["needs"]


def test_a_pull_request_that_changes_the_gateway_route_files_runs_them_in_the_checks_job(tmp_path: Path) -> None:
    """The route test is the gateway-route entry of `make checks` and needs the image's Caddy. The `checks` job installs
    it, so a pull request that also edits a make file (a full plan that is not heavy) meets the route there."""
    caddy = "deploy/fly/model-gateway.caddy"
    for changed in ((caddy,), ("make/checks.mk", caddy), ("make/staging.mk", "deploy/fly/Caddyfile")):
        p = plan(tmp_path, *changed, event="pull_request")
        ran = _check_list_runs(p)
        assert ran == ["checks"], f"{changed} full={p['full']} heavy={p['heavy']}: {ran}"
        for event in ("merge_group", "push"):
            ran = _check_list_runs(plan(tmp_path, *changed, event=event))
            assert len(ran) == 1, f"{event} {changed}: {ran}"
    steps = [s.get("name") or s["run"] for s in _ci_job("checks")["steps"] if "run" in s]
    assert steps.index("Install the image's Caddy for the gateway route check") < steps.index(
        "make -s checks CHECKS_PART=${{ matrix.half }}/2"
    ), steps


def test_no_job_runs_one_entry_of_the_check_list_and_the_plan_has_no_key_for_one(tmp_path: Path) -> None:
    """A job that ran `make checks CHECKS=<name>` patched a plan that skipped `checks` and `repo`. `checks` runs on
    every plan that is not heavy now, so such a job repeats an entry, and a plan key that feeds one is a second place
    to keep the entry's paths."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    single = [n for n, j in jobs.items() for s in j.get("steps", []) if "CHECKS=" in str(s.get("run", ""))]
    assert single == [], single
    p = plan(tmp_path, "make/python.mk", "deploy/fly/Caddyfile", event="pull_request")
    assert {"lint_imports", "gateway_route"}.isdisjoint(p), sorted(p)


def test_release_proof_waits_for_heavy_and_a_pull_request_still_gets_ci_ok() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    # The script tests wait for heavy only as the check list does: never on a narrow plan.
    assert "outputs.full != 'true' || needs.plan.outputs.heavy != 'true'" in jobs["script-tests"]["if"]
    assert "outputs.heavy == 'true'" in jobs["release-proof"]["if"], jobs["release-proof"]["if"]
    # Skipped jobs pass the gate.
    assert _gate({"plan": "success", "repo": "skipped", "store-mssql": "skipped", "release-proof": "skipped"}) == 0


def test_a_develop_push_plans_every_suite_whatever_changed(tmp_path: Path) -> None:
    # Only services/ changed, as in the merges that left develop red: the script tests import services, and the queue's
    # path-based plan never ran them. The workflow looks up no queue run to decide that.
    run = _plan_step()["run"]
    assert "ci-tested" not in run and "merge_group&head_sha" not in run, run
    p = plan(tmp_path, "services/kb-service/src/ops_kb/app.py", ref="refs/heads/develop", event="push")
    assert p["full"] == "true", p
    # A full plan's checks and script tests are repo parts (the `checks` job is for a partial plan), and the pools hold
    # the rest of make verify, the golden SQL Server DDL (pool-deploy) among them.
    parts = [e["part"] for e in json.loads(p["repo_jobs"])]
    assert parts == [*p["repo_pool"].split(), "checks 1/2", "checks 2/2", "scripts 1/2", "scripts 2/2", "sdk"], parts
    services = {
        f"pool-{svc.removesuffix('-service')}" for j in json.loads(p["service_jobs"]) for svc in j["service"].split()
    }
    assert services | set(p["repo_pool"].split()) == verify_pool(), p
    for job in ("repo", "service", "console", "docs", "store-mssql", "usecases"):
        assert _runs(job, p), (job, p)
    assert (p["heavy"], p["release"]) == ("true", "false"), p


def test_a_draft_pull_request_runs_no_job_and_ci_ok_is_skipped_not_failed() -> None:
    """21 of the 60 newest failed pull request runs failed only ci-ok, for being a draft that ran nothing by design.
    A skipped job counts as passed for a required check but is not `success` to box_gate and make queue, which read the
    conclusion, so a draft's head is neither red nor a pass."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    assert "pull_request.draft != true" in jobs["plan"]["if"], jobs["plan"]["if"]
    assert "pull_request.draft != true" in jobs["ready"]["if"], jobs["ready"]["if"]
    # Every other job waits on the plan (or on a job that does), so skipping the plan skips them; ci-ok alone runs.
    for name, job in jobs.items():
        if name in (
            "plan",
            "ready",
            "ci-ok",
            "release-gate",
            "staging",
            "staging-scan",
            "staging-batch",
            "generated-commit",
            "develop-report",
        ):
            continue
        assert "plan" in job["needs"] and "always()" not in str(job.get("if")), name
    assert jobs["ci-ok"]["if"] == CI_OK_IF, jobs["ci-ok"]["if"]
    assert jobs["ci-ok"]["needs"][0] == "plan"
    assert "push" in jobs["staging"]["if"] and "generated" in jobs["generated-commit"]["needs"]


def test_a_pull_request_plans_only_what_it_changed_and_the_merge_queue_plans_the_dependants(tmp_path: Path) -> None:
    changed = "packages/ops_store/src/ops_store/base.py"
    pr = plan(tmp_path, changed, event="pull_request")
    assert (json.loads(pr["packages"]), pr["services"]) == (["ops_store"], "[]"), pr
    queue = plan(tmp_path, changed, event="merge_group")
    assert {"ops_store", "ops_identity"} <= set(json.loads(queue["packages"])) and "kb-service" in queue["services"], (
        queue
    )
    # ci:full on a pull request is a full plan, not the narrow one.
    assert plan(tmp_path, changed, event="pull_request", full="true")["full"] == "true"


def test_a_failing_dependants_command_fails_the_plan(tmp_path: Path) -> None:
    # A fake uv that fails: the plan must stop, not go on with no dependants.
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "uv").write_text("#!/bin/sh\nexit 1\n")
    (fake / "uv").chmod(0o755)
    listed = tmp_path / "changed.txt"
    listed.write_text("packages/ops_store/src/ops_store/base.py\n")
    # GITHUB_REF and CI_FULL are set empty: on an rc branch's runner the inherited ref makes the plan full, and a
    # full plan never asks for the dependants.
    env = {
        **CLEAN_MAKE_ENV,
        "PATH": f"{fake}:{os.environ['PATH']}",
        "GITHUB_EVENT_NAME": "merge_group",
        "GITHUB_REF": "",
        "CI_FULL": "",
    }
    done = subprocess.run(
        ["bash", "scripts/ci-plan.sh", str(listed)], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert done.returncode != 0 and "dependants.py failed" in done.stderr, done


def test_a_main_push_is_still_planned_from_its_changed_paths(tmp_path: Path) -> None:
    p = plan(tmp_path, "docs/deploy/release.md", ref="refs/heads/main", event="push")
    assert (p["docs"], p["full"], p["code"], p["service_jobs"]) == ("true", "false", "false", "[]"), p


def test_a_pull_request_that_changes_scripts_or_a_workflow_runs_the_script_tests(tmp_path: Path) -> None:
    for changed in ("scripts/pr_flow.py", ".github/workflows/ci.yml", "docs/usecases/lib/deployed_guard.py"):
        p = plan(tmp_path, changed, event="pull_request")
        assert _runs("script-tests", p), (changed, p)
    assert not _runs("script-tests", plan(tmp_path, "apps/console/src/x.ts", event="pull_request"))


def test_a_pull_request_that_changes_what_a_script_test_reads_runs_the_script_tests(tmp_path: Path) -> None:
    """The hooks, the actions, the make files and these config files are read by script tests, so a broken one would
    otherwise show first on develop's full run."""
    for changed in (
        ".githooks/pre-push",
        ".github/actions/setup/action.yml",
        ".github/CODEOWNERS",
        "make/git.mk",
        "Makefile",
        "config/quarantine.json",
        "config/review-levels.txt",
        "config/docs-public-paths.txt",
        "config/ci-cache-settings.json",
        "deploy/database/mssql_local.sh",
        # Read by test_connect_model.py, test_stg_db_reset.py and test_compose_interpolation.py.
        "install.sh",
        "deploy/install/install_api.py",
        "deploy/compose/compose.yaml",
        # Built, installed and used by test_python_packages_check.py.
        "sdk/python/src/ops_ai/cli.py",
        "sdk/python/pyproject.toml",
        "packages/ops_plugin_sdk/src/ops_plugin_sdk/validate.py",
        # Read by test_install_images.py.
        "deploy/release/images.sh",
        "docs/deploy/security-scanning.md",
    ):
        p = plan(tmp_path, changed, event="pull_request")
        assert _runs("script-tests", p), (changed, p)
    assert not _runs("script-tests", plan(tmp_path, "config/leak-baseline.txt", event="pull_request"))


def test_a_release_branch_push_runs_the_script_tests_once(tmp_path: Path) -> None:
    p = plan(tmp_path, "scripts/pr_flow.py", ref="refs/heads/rc/1.2.3", event="push")
    assert _runs("repo", p) and {"scripts 1/2", "scripts 2/2"} <= {e["part"] for e in json.loads(p["repo_jobs"])}, p
    assert not _runs("script-tests", p), p


def test_a_change_under_deploy_fly_or_deploy_images_alone_runs_the_script_tests(tmp_path: Path) -> None:
    """test_stg_prototype.py copies files out of deploy/fly and deploy/images, so a change of one of them breaks a
    script test while touching nothing under scripts/. A change of deploy/fly/staging/apps.py alone passed its pull
    request and its queue run with the script tests skipped, and the push to develop, which plans every suite, failed
    on them."""
    for changed in ("deploy/fly/staging/apps.py", "deploy/images/chains"):
        for event in ("pull_request", "merge_group"):
            p = plan(tmp_path, changed, event=event)
            assert (p["full"], _runs("checks", p), _runs("script-tests", p)) == ("false", True, True), (
                event,
                changed,
                p,
            )
    # Other files under deploy/ stay out: the compose and k8s proofs have their own checks.
    assert not _runs("script-tests", plan(tmp_path, "deploy/k8s/base/x.yaml", event="pull_request"))


def test_the_script_tests_are_their_own_job_with_the_environment_they_had_in_checks() -> None:
    checks, scripts = _ci_job("checks"), _ci_job("script-tests")
    assert scripts["name"] == "script tests ${{ matrix.half }}/2"
    run = "make -s python-scripts SCRIPTS_PART=${{ matrix.half }}/2"
    assert [s.get("run") for s in scripts["steps"]].count(run) == 1
    assert run not in [s.get("run") for s in checks["steps"]]
    # Nothing the tests had beside them is left behind: a test that skips without a tool would pass unrun.
    assert scripts["services"] == checks["services"]
    setup = next(s for s in scripts["steps"] if s.get("uses") == "./.github/actions/setup")
    assert setup["with"] == {"node": "true", "browser": "true", "infra": "true"}, setup["with"]
    # No script test runs Caddy (test_stg_deploy.py puts a stub on PATH), so the job does not pull it.
    assert not any("caddy" in s.get("run", "") for s in scripts["steps"])
    # A red one blocks the merge.
    assert "script-tests" in _ci_ok()[0]["needs"] and "script-tests" in _ci_job("ready")["needs"]


def test_the_repo_job_is_one_matrix_entry_per_suite_and_check(tmp_path: Path) -> None:
    p = plan(tmp_path, "make/env.mk")
    parts = [e["part"] for e in json.loads(p["repo_jobs"])]
    assert parts == [*p["repo_pool"].split(), "checks 1/2", "checks 2/2", "scripts 1/2", "scripts 2/2", "sdk"], parts
    assert len(parts) >= 8 and plan(tmp_path, "docs/guide/plugins.md")["repo_jobs"] == "[]"


def test_a_change_to_the_sdk_or_a_file_its_tests_read_runs_the_sdk_entry_alone(tmp_path: Path) -> None:
    read = ["docs/sdk/upgrading.md", *(f"services/platform-service/seed/{f}.json" for f in ("dev-roles", "people"))]
    for changed in ("sdk/python/src/ops_ai/_config.py", "services/kb-service/openapi.json", *read):
        for event in ("pull_request", "merge_group"):
            p = plan(tmp_path, changed, event=event)
            ran = (p["full"], json.loads(p["repo_jobs"]), _runs("repo", p))
            assert ran == ("false", [{"part": "sdk"}], True), (event, changed, ran)


def test_a_change_no_sdk_is_generated_from_starts_no_repo_job(tmp_path: Path) -> None:
    for changed in (
        "services/kb-service/src/ops_kb/app.py",
        "services/kb-service/tests/openapi.json",
        "packages/ops_identity/tests/openapi.json",
    ):
        for event in ("pull_request", "merge_group"):
            p = plan(tmp_path, changed, event=event)
            ran = (p["full"], p["repo_jobs"], _runs("repo", p))
            assert ran == ("false", "[]", False), (event, changed, ran)


def test_a_change_of_the_make_guide_or_the_check_list_is_narrow_and_of_another_make_file_is_full(
    tmp_path: Path,
) -> None:
    """The guide and make/checks.mk decide no service's suite: the check list, the script tests and the docs job's guide
    check, which looks up every make target a guide names, read them. Every other make file can change what a suite
    runs."""
    for event in ("pull_request", "merge_group"):
        for changed in ("make/CLAUDE.md", "make/checks.mk"):
            p = plan(tmp_path, changed, event=event)
            picked = (p["full"], p["service_jobs"], p["checklist"], p["scripts"])
            assert picked == ("false", "[]", "true", "true"), (event, changed, picked)
            assert _runs("docs", p), (event, changed, "a renamed target would leave a guide naming the old one")
            assert _check_list_runs(p) == ["checks"] and _runs("script-tests", p), (event, changed, p)
        for changed in (("make/env.mk",), ("make/python.mk",), ("make/checks.mk", "make/env.mk")):
            assert plan(tmp_path, *changed, event=event)["full"] == "true", (event, changed)


def test_a_migration_runs_the_suites_that_read_it_on_a_pull_request_and_in_the_queue(tmp_path: Path) -> None:
    """The deploy suite reads every service's migrations and the store suite models-service's. Neither runs for a change
    of the service alone, so a migration that broke one was first seen on develop."""
    migration = "services/kb-service/migrations/versions/kb_0042_x.py"
    models = "services/models-service/migrations/versions/models_0042_x.py"
    assert {"pool-deploy", "pool-store"} <= verify_pool()
    for event in ("pull_request", "merge_group"):
        for changed, expected in (
            ((migration,), ["pool-deploy"]),
            ((models,), ["pool-deploy", "pool-store"]),
            ((models, "sdk/python/src/ops_ai/_config.py"), ["pool-deploy", "pool-store", "sdk"]),
            (("services/kb-service/tests/test_migrations.py",), []),
        ):
            p = plan(tmp_path, *changed, event=event)
            ran = (p["full"], sorted(e["part"] for e in json.loads(p["repo_jobs"])), _runs("repo", p))
            assert ran == ("false", expected, bool(expected)), (event, changed, ran)


def test_a_full_plan_with_an_sdk_change_holds_the_sdk_entry_once_and_waits_for_the_queue(tmp_path: Path) -> None:
    for event, starts in (("pull_request", False), ("merge_group", True)):
        p = plan(tmp_path, "make/env.mk", "sdk/python/src/ops_ai/_config.py", event=event)
        ran = (p["full"], [e["part"] for e in json.loads(p["repo_jobs"])].count("sdk"), _runs("repo", p))
        assert ran == ("true", 1, starts), (event, ran)


def test_a_version_only_pull_request_plans_no_job_but_an_rc_push_still_runs_all(tmp_path: Path) -> None:
    jobs = ("checks", "service", "package", "console", "docs", "repo", "store-mssql", "usecases")
    for event in ("pull_request", "merge_group"):
        p = plan(tmp_path, "deploy/release/version", event=event, trivial="true")
        assert all(not _runs(j, p) for j in jobs), (event, p)
    full = plan(tmp_path, "deploy/release/version", ref="refs/heads/rc/1.2.1", event="push", trivial="true")
    assert full["full"] == "true", full
    # The decision is made from the diff in the plan step, never from the branch name.
    run = _plan_step()["run"]
    assert "ci_trivial.py" in run and "CI_TRIVIAL=true" in run and "head_ref" not in run, run


def test_the_release_pull_request_runs_release_gate_alone_and_a_frozen_staging_is_a_notice() -> None:
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    for job in ("plan", "ready"):
        cond = str(ci[job]["if"])
        assert "base_ref == 'main'" in cond and "startsWith(github.head_ref, 'rc/')" in cond, (job, cond)
        assert "draft != true" in cond, (job, cond)
    gate = ci["release-gate"]
    assert "base_ref == 'main'" in gate["if"] and "needs" not in gate, gate
    # The wait (300 x 30 s) ends before the job's timeout, so the last error line prints.
    wait = next(s for s in gate["steps"] if "push run" in s.get("name", ""))
    assert (
        "event=push&branch=$BRANCH&head_sha=$SHA" in wait["run"]
        and "seq 300" in wait["run"]
        and gate["timeout-minutes"] > 150
    ), gate
    # The staging deploy counts only for the candidate's tag with its walk, read from the dispatch run's title.
    title = yaml.safe_load((ROOT / ".github/workflows/deploy-staging.yml").read_text())["run-name"]
    assert "inputs.ref" in title and "inputs.skip_walk" in title, title
    assert "select(.display_title == $title)" in wait["run"] and '"deploy-staging ref=$tag walk=run"' in wait["run"]
    # ci-ok no longer waits for anything outside the suite.
    assert not any("push run" in s.get("name", "") for s in ci["ci-ok"]["steps"]), ci["ci-ok"]["steps"]
    on = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())[True]
    trigger = on["pull_request"]
    assert {"develop", "main", "hotfix/**"} <= set(trigger["branches"]), trigger
    assert {"develop", "main", "rc/[0-9]*", "hotfix/**"} <= set(on["push"]["branches"]), on["push"]
    # A label restarts the run and cancels the one in progress, leaving its ci-ok failed on the same commit.
    assert "labeled" not in trigger["types"], trigger
    staging = yaml.safe_load((ROOT / ".github/workflows/deploy-staging.yml").read_text())["jobs"]
    held = next(s for j in staging.values() for s in j["steps"] if "hold that skipped the deploy" in s.get("name", ""))
    assert "::notice" in held["run"] and "exit 1" not in held["run"], held


def test_the_sql_server_job_has_one_matrix_entry_per_service_with_a_store_and_all_run_side_by_side(
    tmp_path: Path,
) -> None:
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["store-mssql"]
    assert job["strategy"]["fail-fast"] is False and job["timeout-minutes"] == 45, job["strategy"]
    entries = {e["unit"] for e in json.loads(plan(tmp_path, "services/kb-service/src/ops_kb/app.py")["mssql_jobs"])}
    # A new service with a store folder cannot be left out of the SQL Server run.
    with_store = {p.parents[2].name for p in (ROOT / "services").glob("*/src/*/store")}
    assert with_store and with_store <= entries and "packages" in entries, (with_store, entries)
    assert plan(tmp_path, "docs/guide/plugins.md")["mssql_jobs"] == "[]"


def test_a_hung_sql_server_run_prints_the_hang_report_after_any_number_of_failures(tmp_path: Path) -> None:
    report = [
        "hang: main was in tests/store/test_x.py::test_y[mssql] for 300 s",
        "database: 100 connection(s) to ops_test and its copies",
        *(f"pid {n} | ops_test | client backend | active | waits on Lock:relation | for 12 s" for n in range(100, 200)),
        "machine: memory free 512 MB",
        "hang: what the tests and the database waited for: /tmp/ops-test-hang/run-1/hang.txt",
    ]
    # One SQL Server pass, so the step fails for pytest's exit code and not for a run that tested one database.
    before = ["tests/store/test_x.py::test_ok[mssql] PASSED [  1%]"]
    before += [f"tests/store/test_x.py::test_{i}[mssql] FAILED [ 50%]" for i in range(70)]
    (tmp_path / "pytest.txt").write_text("\n".join([*before, *report]) + "\n")
    uv = tmp_path / "bin" / "uv"
    uv.parent.mkdir()
    uv.write_text(f'#!/bin/sh\n[ "$2" = pytest ] || exit 0\ncat "{tmp_path}/pytest.txt"\nexit 1\n')
    uv.chmod(0o755)
    name = "The service's store tests on both databases"
    action = yaml.safe_load((ROOT / ".github/actions/store-mssql/action.yml").read_text())
    step = next(s for s in action["runs"]["steps"] if s.get("name") == name)
    env = {
        **os.environ,
        "PATH": f"{uv.parent}:{os.environ['PATH']}",
        "SERVICE": "kb-service",
        "SHARD": "",
        "OPS_TEST_DATABASE_URL": "postgresql://unused",
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }
    shell = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]]
    out = subprocess.run(shell, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert out.returncode == 1, out.stderr
    missing = [line for line in report if line not in out.stdout]
    assert missing == [], out.stdout[-600:]


def _gate_repos(tmp_path: Path, weaken: str) -> tuple[Path, str, dict[str, str]]:
    """An origin whose develop holds the real gate and whose feat branch replaces `weaken` with an exit 0, cloned to a
    work tree at feat; returns the work tree, the base sha and the env the base-copy step runs with."""
    up, work = tmp_path / "up", tmp_path / "work"
    (up / "scripts" / "agents").mkdir(parents=True)
    (up / "config").mkdir()
    for f in [*ROOT.joinpath("scripts").glob("*.py"), *ROOT.joinpath("scripts/agents").glob("*.py")]:
        (up / f.relative_to(ROOT)).write_text(f.read_text())
    (up / "config/quarantine.json").write_text((ROOT / "config/quarantine.json").read_text())

    def git(*a: str) -> str:
        return subprocess.run(["git", "-C", str(up), *a], capture_output=True, text=True, check=True).stdout.strip()

    ident = ("-c", "user.name=t", "-c", "user.email=t@t")
    git("init", "-q")
    git("add", "-A")
    git(*ident, "commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    git("branch", "develop")
    git("checkout", "-qb", "feat")
    (up / "scripts" / weaken).write_text("import sys\nsys.exit(0)\n")
    git(*ident, "commit", "-qam", "weakened head")
    subprocess.run(["git", "clone", "-q", str(up), str(work)], check=True)
    (tmp_path / "runner").mkdir()
    # A pull request names its base branch: the event's base sha can predate what is on develop now.
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ["HOME"],
        "BASE_REF": "develop",
        "RUNNER_TEMP": str(tmp_path / "runner"),
    }
    env["GITHUB_ENV"] = str(tmp_path / "github_env")
    step = next(s for s in _ci_ok()[0]["steps"] if s.get("name") == "The base revision's copy of the gate")
    subprocess.run(["bash", "-c", step["run"]], cwd=work, env=env, check=True, capture_output=True)
    if Path(env["GITHUB_ENV"]).exists():
        for line in Path(env["GITHUB_ENV"]).read_text().splitlines():
            key, _, value = line.partition("=")
            env[key] = value
    return work, base, env


def test_ci_ok_judges_a_pull_request_with_the_base_branchs_gate(tmp_path: Path) -> None:
    """ci-ok ran the pull request's own gate: a head that made ci_ok.py, or a module it imports, exit 0 passed its own
    red run."""
    for weaken in ("ci_ok.py", "atomic_json.py"):
        work, _, env = _gate_repos(tmp_path / weaken, weaken)
        (work / "needs.json").write_text('{"plan": {"result": "success"}}')
        (work / "jobs.json").write_text('{"jobs": [{"name": "usecases (1)", "conclusion": "failure"}]}')
        run = next(s for s in _ci_ok()[0]["steps"] if s.get("name", "").startswith("A red job fails"))["run"]
        gate = run.splitlines()[-1].replace(
            '"$RUNNER_TEMP/needs.json" "$RUNNER_TEMP/jobs.json"', "needs.json jobs.json"
        )
        gate = gate.replace('"$GATE', '"${GATE:-scripts}')
        out = subprocess.run(["bash", "-c", gate], cwd=work, env=env, capture_output=True, text=True, check=False)
        assert out.returncode == 1, (weaken, "the pull request's weakened gate judged its own run", out.stderr[-300:])


def test_ci_ok_codeql_step_passes_when_the_base_gate_predates_it(tmp_path: Path) -> None:
    """With the base's ci_ok.py, an open pull request based before --codeql existed failed ci-ok with exit 2; and a base
    gate that has --codeql but crashes must fail, not read as one that predates the gate."""
    (tmp_path / "scripts").mkdir()
    step = next(s for s in _ci_ok()[0]["steps"] if "--codeql" in s.get("run", ""))
    env = {"PATH": os.environ["PATH"], "GITHUB_EVENT_NAME": "pull_request", "PR_NUMBER": "5"}
    env["GATE"] = str(tmp_path / "scripts")
    gate = tmp_path / "scripts/ci_ok.py"
    gate.write_text('import sys\nprint("usage: ci_ok.py <needs> <jobs> | --self-test", file=sys.stderr)\nsys.exit(2)\n')
    out = subprocess.run(
        ["bash", "-c", step["run"]], cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    assert out.returncode == 0 and "codeql gate: base predates the gate, skipped" in out.stdout, out.stdout + out.stderr
    gate.write_text('"""ci_ok.py --codeql"""\nimport missing_module\n')
    out = subprocess.run(
        ["bash", "-c", step["run"]], cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    assert out.returncode != 0 and "predates" not in out.stdout, out.stdout + out.stderr


def _modules_the_gate_imports() -> list[str]:
    """The modules pr_flow.py imports that a file of the same name in the folder it runs from would replace. A built-in
    or frozen module (sys, os) is found before any folder, so planting one changes nothing."""
    tree = ast.parse((ROOT / "scripts/pr_flow.py").read_text())
    names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {
        n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module and n.level == 0
    }
    return sorted(m for m in names if (importlib.util.find_spec(m).origin or "").endswith(".py"))  # type: ignore[union-attr]


def test_the_ready_gate_runs_without_the_modules_of_the_pull_request(tmp_path: Path) -> None:
    """`python3 scripts/pr_flow.py` put the pull request's own scripts/ first on the import path, so a scripts/json.py
    it added ran inside the gate that judges it, and exited 0. The gate now runs isolated (no script folder, no working
    folder on the path), and the queue's run takes develop's copy of it outside the checkout."""
    planted = _modules_the_gate_imports()
    assert {"json", "subprocess", "re"} <= set(planted), planted
    ready = {s["name"]: s for s in _ci_job("ready")["steps"] if "name" in s}
    ident = ("-c", "user.name=t", "-c", "user.email=t@t")
    for queue_run in (True, False):
        where = tmp_path / ("queue" if queue_run else "pull")
        up, work = where / "up", where / "work"
        (up / "scripts").mkdir(parents=True)
        (up / "scripts/pr_flow.py").write_text((ROOT / "scripts/pr_flow.py").read_text())

        def git(*a: str, _up: Path = up) -> str:
            return subprocess.run(
                ["git", "-C", str(_up), *a], capture_output=True, text=True, check=True
            ).stdout.strip()

        git("init", "-q")
        git("add", "-A")
        git(*ident, "commit", "-qm", "base")
        base = git("rev-parse", "HEAD")
        git("branch", "develop")
        git("checkout", "-qb", "feat")
        for name in planted:
            (up / "scripts" / f"{name}.py").write_text(
                f'import sys\nopen("planted-{name}", "w").close()\nsys.exit(0)\n'
            )
        if queue_run:
            # The queue judges the entry with develop's gate, not with this pull request's edit of it.
            (up / "scripts/pr_flow.py").write_text("import sys\nsys.exit(0)\n")
        git(*ident, "add", "-A")
        git(*ident, "commit", "-qm", "a pull request that plants a module for every import of the gate")
        subprocess.run(["git", "clone", "-q", str(up), str(work)], check=True)
        (where / "runner").mkdir()
        env = {
            "PATH": os.environ["PATH"],
            "HOME": os.environ["HOME"],
            "BASE": base,
            "RUNNER_TEMP": str(where / "runner"),
            "GITHUB_ENV": str(where / "github_env"),
            "NEEDS": '{"checks": {"result": "failure"}}',
        }
        if queue_run:
            copy = ready["The base revision's copy of the gate"]["run"]
            subprocess.run(["bash", "-c", copy], cwd=work, env=env, check=True, capture_output=True)
            exported = where / "github_env"
            for line in exported.read_text().splitlines() if exported.exists() else []:
                key, _, value = line.partition("=")
                env[key] = value
        out = subprocess.run(
            ["bash", "-c", ready["Ready for the queue"]["run"]],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        ran = sorted(p.name for p in work.glob("planted-*"))
        assert ran == [], (queue_run, "a module the pull request planted ran inside the gate", ran)
        assert out.returncode == 1 and "job checks is failure" in out.stdout, (queue_run, out.stdout, out.stderr[-300:])


def _pull_request_test_merge(tmp_path: Path, pr_file: str) -> tuple[Path, str]:
    """A repo shaped like a pull request's checkout: develop gained a Makefile change after the PR's base (A), and HEAD
    is the test merge of the PR's commit into develop's tip, first parent the tip. Returns (repo, A)."""
    repo = tmp_path / "repo"
    for name in ("ci-plan.sh", "verify-changed.sh", "ci_cache.py", "dependants.py"):
        (repo / "scripts").mkdir(parents=True, exist_ok=True)
        (repo / "scripts" / name).write_text((ROOT / "scripts" / name).read_text())
    (repo / "scripts" / "verify-changed.sh").chmod(0o755)
    (repo / "make").mkdir(exist_ok=True)
    (repo / "make" / "python.mk").write_text("VERIFY_POOL = pool-a\n")
    (repo / "services" / "a-service").mkdir(parents=True)
    (repo / "services" / "a-service" / "Makefile").write_text("verify:\n\t@true\n")
    # The result cache reads the workspace and the settings each service declares (scripts/ci_cache.py).
    (repo / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["services/a-service"]\n')
    (repo / "services" / "a-service" / "pyproject.toml").write_text('[project]\nname = "ops-a-service"\n')
    (repo / "config").mkdir()
    (repo / "config" / "ci-cache-settings.json").write_text("{}\n")
    (repo / "Makefile").write_text("# v1\n")
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]

    def run(*args: str) -> str:
        return subprocess.run([*git, *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    run("init", "-q", "-b", "develop")
    run("add", "-A")
    run("commit", "-qm", "base")
    base = run("rev-parse", "HEAD")
    run("switch", "-qc", "pr")
    (repo / pr_file).parent.mkdir(parents=True, exist_ok=True)
    (repo / pr_file).write_text("# the pull request's change\n")
    run("add", "-A")
    run("commit", "-qm", "pr")
    run("switch", "-q", "develop")
    (repo / "Makefile").write_text("# v2\n")
    run("commit", "-qam", "develop gains a Makefile change")
    run("switch", "-qc", "merge")
    run("merge", "-q", "--no-ff", "-m", "test merge", "pr")
    return repo, base


def _plan_of_pull_request(repo: Path, base: str) -> list[str]:
    done = subprocess.run(
        ["bash", "scripts/ci-plan.sh", base],
        cwd=repo,
        # Blanked like plan() does: a runner's own GITHUB_REF (an rc or hotfix branch) would make the plan full.
        env={
            **CLEAN_MAKE_ENV,
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_REF": "",
            "CI_FULL": "",
            "CI_TRIVIAL": "",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.splitlines()


def test_a_pull_request_is_planned_from_the_base_tip_not_from_the_lagging_base_sha(tmp_path: Path) -> None:
    repo, base = _pull_request_test_merge(tmp_path, "services/a-service/a.py")
    assert "full=false" in _plan_of_pull_request(repo, base)


def test_a_pull_request_that_changes_the_makefile_is_still_a_full_plan(tmp_path: Path) -> None:
    repo, base = _pull_request_test_merge(tmp_path, "make/x.mk")
    assert "full=true" in _plan_of_pull_request(repo, base)


def test_the_plan_job_checks_out_the_test_merge_so_head_caret_one_is_the_base_tip() -> None:
    steps = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["plan"]["steps"]
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout"))
    assert checkout.get("with") == {"fetch-depth": 0}, checkout  # no `ref:`: the default is refs/pull/N/merge


def test_a_pull_request_drops_a_service_job_that_has_a_green_result_and_a_changed_input_runs_it(tmp_path: Path) -> None:
    store = tmp_path / "store"
    change = "services/documents-service/src/ops_documents/app.py"
    pr = {"event": "pull_request", "extra_env": {"CI_CACHE_DIR": str(store)}}
    cold = plan(tmp_path, change, **pr)
    keys = json.loads(cold["cache_keys"])
    assert "documents-service verify" in keys and cold["reused"] == "{}", cold
    ci_cache.record(ci_cache.DirStore(store), keys["documents-service verify"], "success", ci_cache_develop_push())
    warm = plan(tmp_path, change, **pr)
    assert (json.loads(warm["service_jobs"]), json.loads(warm["reused"])) == ([], {"documents-service verify": ""}), (
        warm
    )
    # A setting the job declares changes the hash, so the same plan with another value runs it.
    other = {"CI_CACHE_DIR": str(store), "OPS_DATABASE_URL": "postgresql://elsewhere/ops"}
    missed = plan(tmp_path, change, event="pull_request", extra_env=other)
    assert [j["service"] for j in json.loads(missed["service_jobs"])] == ["documents-service"], missed
    # A release branch is a full plan that always runs, whatever the store holds.
    push = plan(tmp_path, change, event="push", ref="refs/heads/rc/1.0.0", extra_env={"CI_CACHE_DIR": str(store)})
    assert push["reused"] == "{}" and any(
        j["service"] == "documents-service" for j in json.loads(push["service_jobs"])
    ), push


def ci_cache_develop_push() -> dict[str, str]:
    return {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/develop"}


def test_a_ci_full_pull_request_reads_nothing_so_it_runs_every_service_job(tmp_path: Path) -> None:
    """[ci full] and the ci:full label are how a person forces the suites for a change outside every input set."""
    store = tmp_path / "store"
    pr = {"event": "pull_request", "full": "true", "extra_env": {"CI_CACHE_DIR": str(store)}}
    cold = plan(tmp_path, "docs/guide/x.md", **pr)
    for key in json.loads(cold["cache_keys"]).values():
        ci_cache.record(ci_cache.DirStore(store), key, "success", ci_cache_develop_push())
    warm = plan(tmp_path, "docs/guide/x.md", **pr)
    assert warm["reused"] == "{}", warm["reused"]
    assert warm["service_jobs"] == cold["service_jobs"] != "[]"


QUEUE_RUN_URL = "https://github.com/o/r/actions/runs/7001"


def queue_run(branch: str, event: str = "merge_group") -> dict[str, Any]:
    """The CI workflow's run that was going while the entries were made (01:00 to 01:30; they say 01:20)."""
    return {
        "id": 7001,
        "html_url": QUEUE_RUN_URL,
        "event": event,
        "head_branch": branch,
        "status": "completed",
        "conclusion": "success",
        "created_at": "2026-12-22T01:00:00Z",
        "updated_at": "2026-12-22T01:30:00Z",
    }


def test_develops_plan_after_a_merge_reuses_the_queues_entry_and_a_pull_request_does_not(tmp_path: Path) -> None:
    """The queue saves on its own ref, which develop cannot restore from; the cache list shows it, and its entry says
    that exact input hash passed on the tree develop now holds."""
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "gh").write_text(
        "#!/usr/bin/env bash\n"
        'case "$*" in\n'
        '  *actions/workflows/ci.yml/runs*) cat "$FAKE_GH_RUNS" ;;\n'
        '  *actions/caches*) cat "$FAKE_GH_CACHES" ;;\n'
        '  *) echo "unexpected gh call: $*" >&2; exit 1 ;;\n'
        "esac\n"
    )
    (fake / "gh").chmod(0o755)
    caches, runs = tmp_path / "caches.json", tmp_path / "runs.json"
    caches.write_text('{"actions_caches": []}')
    runs.write_text('{"workflow_runs": []}')
    env = {
        "CI_CACHE_LOOKUP": "gh",
        "GITHUB_REPOSITORY": "o/r",
        "FAKE_GH_CACHES": str(caches),
        "FAKE_GH_RUNS": str(runs),
        "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}",
    }
    change = "services/documents-service/src/ops_documents/app.py"
    develop = {"event": "push", "ref": "refs/heads/develop", "extra_env": env}
    cold = plan(tmp_path, change, **develop)
    assert cold["reused"] == "{}", cold["reused"]
    queue_branch = "gh-readonly-queue/develop/pr-5-abc"
    made = "2026-12-22T01:20:00Z"
    queued = [
        {"key": k, "ref": f"refs/heads/{queue_branch}", "created_at": made}
        for k in json.loads(cold["cache_keys"]).values()
    ]
    caches.write_text(json.dumps({"actions_caches": queued}))
    # The entries alone prove nothing: a branch pushed under the queue's prefix can save them too. With no queue run
    # behind them, develop runs every job.
    runs.write_text(json.dumps({"workflow_runs": [queue_run(queue_branch, event="push")]}))
    forged = plan(tmp_path, change, **develop)
    assert forged["reused"] == "{}" and forged["service_jobs"] == cold["service_jobs"], forged
    runs.write_text(json.dumps({"workflow_runs": [queue_run(queue_branch)]}))
    warm = plan(tmp_path, change, **develop)
    assert json.loads(warm["service_jobs"]) == [], warm["service_jobs"]
    assert json.loads(warm["reused"]) == dict.fromkeys(json.loads(cold["cache_keys"]), QUEUE_RUN_URL), warm
    # The log of a plan that skipped a job says which run holds its result and where it came from.
    assert "documents-service verify reused" in warm.stderr and "queue" in warm.stderr, warm.stderr
    assert "7001" in warm.stderr and QUEUE_RUN_URL in warm.stderr, warm.stderr
    # A pull request reads develop's entries only, so an entry the queue made is not one it may reuse.
    pr = plan(tmp_path, change, event="pull_request", extra_env=env)
    assert pr["reused"] == "{}" and "documents-service" in pr["service_jobs"], pr


def fake_gh_that_fails(tmp_path: Path, message: str) -> dict[str, str]:
    """A `gh` on the PATH that exits 1 with `message`, as it does when the API rate-limits the token."""
    fake = tmp_path / "bin-fails"
    fake.mkdir()
    (fake / "gh").write_text(f'#!/usr/bin/env bash\necho "{message}" >&2\nexit 1\n')
    (fake / "gh").chmod(0o755)
    return {"CI_CACHE_LOOKUP": "gh", "GITHUB_REPOSITORY": "o/r", "PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"}


def test_a_cache_list_that_fails_leaves_every_job_running_and_the_warning_names_the_cause(tmp_path: Path) -> None:
    """The cache is an optimisation: a rate limit, a timeout or a down API must cost the saving, never a skipped suite
    or a red plan."""
    develop = {"event": "push", "ref": "refs/heads/develop"}
    without = plan(tmp_path, "make/env.mk", **develop)
    failing = plan(
        tmp_path, "make/env.mk", **develop, extra_env=fake_gh_that_fails(tmp_path, "API rate limit exceeded")
    )
    assert failing["service_jobs"] == without["service_jobs"] != "[]", "a job was dropped because the list failed"
    assert not json.loads(failing["reused"]), failing["reused"]
    assert json.loads(failing["cache_keys"]) == json.loads(without["cache_keys"]), "the jobs still store their result"
    assert "::warning" in failing.stderr and "API rate limit exceeded" in failing.stderr, failing.stderr


def test_every_service_that_can_verify_itself_has_a_pool_and_a_typecheck_gate() -> None:
    """A service folder with a verify target that no pool runs is tested by nobody: `make verify` and the hosted run
    start only the pools, and the commit gate type-checks only the listed services."""
    typed = subprocess.run(
        ["make", "-s", "-f", "make/checks.mk", "-f", "/dev/stdin", "print-typed"],
        cwd=ROOT,
        env=CLEAN_MAKE_ENV,
        input="print-typed: ; @echo $(TYPED_SERVICES)\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    pool = verify_pool()
    unrun: list[str] = []
    for makefile in sorted((ROOT / "services").glob("*/Makefile")):
        name = makefile.parent.name
        targets = makefile.read_text()
        if re.search(r"^verify:", targets, re.M) and f"pool-{name.removesuffix('-service')}" not in pool:
            unrun.append(f"{name}: no pool")
        if re.search(r"^typecheck:", targets, re.M) and name not in typed:
            unrun.append(f"{name}: not type-checked")
    assert unrun == [], unrun


def test_the_sql_server_list_and_each_services_both_databases_list_name_the_same_files() -> None:
    """A file only in the conftest never runs on SQL Server in CI; one only in the JSON is deselected there (TS6)."""
    listed = json.loads((ROOT / "scripts/mssql-store-tests.json").read_text())["services"]
    seen = []
    for conftest in sorted(ROOT.glob("services/*/tests/conftest.py")):
        for node in ast.parse(conftest.read_text()).body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "BOTH_DATABASES":
                assert isinstance(node.value, ast.Call)
                service = conftest.parts[-3]
                both, in_ci = ast.literal_eval(node.value.args[0]), {Path(f).name for f in listed[service]}
                assert both == in_ci, (service, sorted(both ^ in_ci))
                seen.append(service)
    assert seen, "no conftest names BOTH_DATABASES; this test reads nothing"
