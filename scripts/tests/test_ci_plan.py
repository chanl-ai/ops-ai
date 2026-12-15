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
import ci_local

ROOT = Path(__file__).resolve().parents[2]
# Run under `make python-verify VERIFY_POOL=...` (ci.yml's repo job), the inner make would inherit that override
# through MAKEFLAGS and print the job's pool, not the full one the plan is built from.
CLEAN_MAKE_ENV = {k: v for k, v in os.environ.items() if k not in ("MAKEFLAGS", "MFLAGS", "MAKELEVEL")}


def plan(
    tmp_path: Path, *changed: str, ref: str = "", full: str = "", event: str = "", trivial: str = ""
) -> dict[str, str]:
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
        },
        capture_output=True,
        text=True,
        check=True,
    )
    return dict(line.split("=", 1) for line in out.stdout.splitlines() if "=" in line)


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
    agents = sorted(j["part"] for j in jobs if j["service"] == "agents-service")
    assert agents == ["checks"] + [f"test {i}/4" for i in range(1, 5)], agents
    tools = sorted(j["part"] for j in jobs if j["service"] == "tools-service")
    assert tools == ["checks", "test 1/3", "test 2/3", "test 3/3"], tools
    # The short verifies share one job, which names each service; the long ones keep their own.
    verify = [j["service"] for j in jobs if j["part"] == "verify"]
    assert {"documents-service", "files-service", "models-service", "runner-service"} in [
        set(v.split()) for v in verify
    ]
    assert {"kb-service", "platform-service"} <= set(verify), verify


def test_a_service_change_runs_that_service_and_no_repo_job(tmp_path: Path) -> None:
    p = plan(tmp_path, "services/kb-service/src/ops_kb/app.py")
    assert (p["full"], p["repo_pool"]) == ("false", ""), p
    assert json.loads(p["service_jobs"]) == [{"service": "kb-service", "part": "verify"}], p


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
    assert (job.get("name"), job.get("if")) == ("ci-ok", "always()"), job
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
    # ci-ok runs always and waits on every job, so it reports on the queue's run.
    assert ci["jobs"]["ci-ok"]["if"] == "always()" and "plan" in ci["jobs"]["ci-ok"]["needs"]


def test_the_plan_of_a_main_push_starts_from_the_last_green_commit_not_the_event_before() -> None:
    run = _plan_step()["run"]
    assert "ci-last-green.sh" in run and "CI_FULL=true" in run, run
    # A develop push is a full plan whatever its base, so the workflow looks up no base for it.
    assert '"$GITHUB_REF" = refs/heads/main' in run and "refs/heads/develop" not in run, run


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
    # A service change plans store-mssql for the queue; a change of the make files plans the full repo job.
    for changed in ("services/kb-service/src/ops_kb/app.py", "make/env.mk"):
        pr = plan(tmp_path, changed, event="pull_request")
        assert (pr["heavy"], _runs("store-mssql", pr), _runs("repo", pr)) == ("false", False, False), pr
        for event in ("merge_group", "push"):
            assert plan(tmp_path, changed, event=event)["heavy"] == "true"
    # SQL Server never runs on a pull request, a store change included; the queue runs it whenever the plan says mssql.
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
        assert (pr["store"], _runs("store-mssql", pr), _runs("store-mssql", queue)) == ("true", False, True), changed
        # The golden SQL Server DDL needs no server, so a pull request and the queue both run it on a store change.
        assert (_runs("golden-ddl", pr), _runs("golden-ddl", queue)) == (True, True), changed
    assert _runs("store-mssql", plan(tmp_path, "services/kb-service/src/ops_kb/app.py", event="merge_group"))
    assert not _runs("store-mssql", plan(tmp_path, "docs/x.md", event="merge_group"))
    assert _runs("repo", plan(tmp_path, "make/env.mk", event="push"))
    # Labelled ci:full, a pull request still runs everything, SQL Server included.
    assert _runs("repo", plan(tmp_path, "make/env.mk", event="pull_request", full="true"))
    assert _runs("store-mssql", plan(tmp_path, "make/env.mk", event="pull_request", full="true"))


# The jobs that read the import contracts (.importlinter), the lint-imports entry of `make checks`: the checks job and
# the repo job's checks part run the whole list; the lint-imports job runs that one entry alone.
LINT_IMPORTS_JOBS = ("checks", "repo", "lint-imports")


def _lint_imports_jobs(p: dict[str, str]) -> list[str]:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    return [j for j in LINT_IMPORTS_JOBS if j in jobs and _runs(j, p)]


def test_every_run_that_changes_python_under_services_or_packages_reads_the_import_contracts(tmp_path: Path) -> None:
    """Covers a pull request, the merge queue and a push to develop. A push to rc/* or hotfix/* (release=true) is not
    covered: it runs both `checks` and `repo`, so it reads the contracts twice, as it did before the lint-imports job.
    """
    # A change of make/python.mk makes a full plan, which a pull request runs without `checks` (it needs full != true)
    # and without `repo` (heavy waits for the queue): a new `import httpx` in documents-service passed the pull request
    # and broke http-clients-in-their-owners in two queue runs.
    renditions = "services/documents-service/src/ops_documents/renditions.py"
    for changed in (
        (renditions,),
        ("packages/ops_identity/src/ops_identity/client.py",),
        ("make/python.mk", renditions),
        ("make/env.mk", ".importlinter"),
    ):
        for event in ("pull_request", "merge_group", "push"):
            p = plan(tmp_path, *changed, event=event)
            # At most one job runs the whole list on these plans (a narrow plan's `checks` job already runs the
            # entry; a second repeats it). The lint-imports job may sit beside `checks` on a pull request's full
            # plan, where `checks` now runs too and holds the same entry.
            jobs = _lint_imports_jobs(p)
            whole_list = [j for j in jobs if j != "lint-imports"]
            assert jobs and len(whole_list) <= 1, (
                f"{event} {changed} full={p['full']} heavy={p['heavy']}: jobs reading contracts {jobs}"
            )


def test_the_lint_imports_job_is_the_check_list_entry_alone_run_on_a_pull_request_and_waited_for(
    tmp_path: Path,
) -> None:
    # One command: the entry of make/checks.mk picked by name, never a second copy of the lint-imports call.
    runs = [s["run"] for s in _ci_job("lint-imports")["steps"] if "run" in s]
    assert runs == ["make -s checks CHECKS=lint-imports"], runs
    listed = subprocess.run(
        ["make", "-s", "checks-list", "CHECKS=lint-imports"],
        cwd=ROOT,
        env=CLEAN_MAKE_ENV,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert [line.split("\t")[0] for line in listed] == ["lint-imports"], listed
    # A pull request runs it beside the rest; the queue and a push have the whole list in the repo job.
    renditions = "services/documents-service/src/ops_documents/renditions.py"
    for event, expected in (("pull_request", True), ("merge_group", False), ("push", False)):
        assert _runs("lint-imports", plan(tmp_path, "make/python.mk", renditions, event=event)) is expected, event
    # A narrow plan has the checks job, which runs the whole list, so this job is not planned beside it.
    narrow = plan(tmp_path, renditions, event="pull_request")
    assert (narrow["full"], _runs("checks", narrow), narrow["lint_imports"]) == ("false", True, "false"), narrow
    # Nothing under services/ or packages/ changed: nothing to read.
    for changed in ("docs/guide/plugins.md", "apps/console/src/app.tsx"):
        assert not _runs("lint-imports", plan(tmp_path, changed, event="pull_request")), changed


def _check_list_runs(p: dict[str, str]) -> list[str]:
    """The jobs of ci.yml that run `make checks` whole for this plan: the `checks` job, and the repo job's `checks`
    part (python-checks calls the list)."""
    runs = ["checks"] if _runs("checks", p) else []
    if _runs("repo", p):
        runs += [f"repo {e['part']}" for e in json.loads(p["repo_jobs"]) if e["part"] == "checks"]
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
    # A narrow plan keeps its one `checks` job, and a documents-only change still has nothing for it.
    assert _check_list_runs(plan(tmp_path, renditions, event="pull_request")) == ["checks"]
    assert _check_list_runs(plan(tmp_path, "docs/guide/plugins.md", event="pull_request")) == []
    # ci-ok and ready wait for the job, so a red `checks` blocks the merge.
    assert "checks" in _ci_ok()[0]["needs"]
    assert "checks" in _ci_job("ready")["needs"]


# The jobs that run the gateway-route entry of `make checks` (the model gateway's route under the image's Caddy): the
# checks job and the repo job's checks part run the whole list; the gateway-route job runs that one entry alone.
GATEWAY_ROUTE_JOBS = ("checks", "repo", "gateway-route")


def _gateway_route_jobs(p: dict[str, str]) -> list[str]:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    return [j for j in GATEWAY_ROUTE_JOBS if j in jobs and _runs(j, p)]


def test_every_run_that_changes_the_gateway_route_files_runs_the_route_check_once(tmp_path: Path) -> None:
    """A change of make/checks.mk or any make file plans the full suite, which a pull request runs without `checks`
    (it needs full != true) and without `repo` (heavy waits for the queue), so the Caddyfile's route check, the only
    one that runs it under a real Caddy, first ran in the merge queue."""
    caddy = "deploy/fly/model-gateway.caddy"
    for changed in ((caddy,), ("make/checks.mk", caddy), ("make/staging.mk", "deploy/fly/Caddyfile")):
        for event in ("pull_request", "merge_group", "push"):
            p = plan(tmp_path, *changed, event=event)
            jobs = _gateway_route_jobs(p)
            # Exactly one: a narrow plan's `checks` job runs the entry, and the queue's `repo` job on a full one.
            assert len(jobs) == 1, (
                f"{event} {changed} full={p['full']} heavy={p['heavy']}: jobs running the check {jobs}"
            )
    # Files the route check does not read leave the job out, whatever else the plan is.
    for changed in ("make/env.mk", "deploy/fly/stg_prototype.sh"):
        assert "gateway-route" not in _gateway_route_jobs(plan(tmp_path, changed, event="pull_request")), changed


def test_the_gateway_route_job_installs_the_images_caddy_and_runs_the_check_list_entry_alone() -> None:
    steps = [s for s in _ci_job("gateway-route")["steps"] if "run" in s]
    # One command: the entry of make/checks.mk picked by name, as the lint-imports job does.
    assert steps[-1]["run"] == "make -s checks CHECKS=gateway-route", steps
    # The same Caddy step as the checks job's, so the pin the test runs under is the one the image ships.
    install = "Install the image's Caddy for the gateway route check"
    mine = [s["run"] for s in steps if s.get("name") == install]
    theirs = [s["run"] for s in _ci_job("checks")["steps"] if s.get("name") == install]
    assert mine == theirs and len(mine) == 1, (mine, theirs)


def test_release_proof_waits_for_heavy_and_a_pull_request_still_gets_ci_ok() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    script_step = next(s for s in jobs["checks"]["steps"] if s.get("name") == "Script tests")
    assert "heavy" not in script_step["if"], script_step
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
    assert parts == [*p["repo_pool"].split(), "checks", "scripts", "sdk"], parts
    services = {
        f"pool-{svc.removesuffix('-service')}" for j in json.loads(p["service_jobs"]) for svc in j["service"].split()
    }
    assert services | set(p["repo_pool"].split()) == verify_pool(), p
    for job in ("repo", "service", "console", "docs", "store-mssql", "usecases"):
        assert _runs(job, p), (job, p)
    assert (p["heavy"], p["release"]) == ("true", "false"), p


def test_a_draft_pull_request_runs_no_job_but_ci_ok_still_reports() -> None:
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
        ):
            continue
        assert "plan" in job["needs"] and "always()" not in str(job.get("if")), name
    assert jobs["ci-ok"]["if"] == "always()" and jobs["ci-ok"]["needs"][0] == "plan"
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
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    step = next(s for s in jobs["checks"]["steps"] if s.get("name") == "Script tests")
    for changed in ("scripts/pr_flow.py", ".github/workflows/ci.yml", "docs/usecases/lib/deployed_guard.py"):
        p = plan(tmp_path, changed, event="pull_request")
        assert ci_local.condition(step["if"], p) is True, (changed, p)
    assert ci_local.condition(step["if"], plan(tmp_path, "apps/console/src/x.ts", event="pull_request")) is False


def test_a_change_under_deploy_fly_or_deploy_images_alone_runs_the_script_tests(tmp_path: Path) -> None:
    """test_stg_prototype.py copies files out of deploy/fly and deploy/images, so a change of one of them breaks a
    script test while touching nothing under scripts/. A change of deploy/fly/staging/apps.py alone passed its pull
    request and its queue run with the script tests skipped, and the push to develop, which plans every suite, failed
    on them."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    step = next(s for s in jobs["checks"]["steps"] if s.get("name") == "Script tests")
    for changed in ("deploy/fly/staging/apps.py", "deploy/images/chains"):
        for event in ("pull_request", "merge_group"):
            p = plan(tmp_path, changed, event=event)
            assert (p["full"], _runs("checks", p), ci_local.condition(step["if"], p)) == ("false", True, True), (
                event,
                changed,
                p,
            )
    # Other files under deploy/ stay out: the compose and k8s proofs have their own checks.
    assert ci_local.condition(step["if"], plan(tmp_path, "deploy/k8s/base/x.yaml", event="pull_request")) is False


def test_the_repo_job_is_one_matrix_entry_per_suite_and_check(tmp_path: Path) -> None:
    p = plan(tmp_path, "make/env.mk")
    parts = [e["part"] for e in json.loads(p["repo_jobs"])]
    assert parts == [*p["repo_pool"].split(), "checks", "scripts", "sdk"], parts
    assert len(parts) >= 8 and plan(tmp_path, "docs/guide/plugins.md")["repo_jobs"] == "[]"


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
    assert job["strategy"]["fail-fast"] is False and job["timeout-minutes"] == 30, job["strategy"]
    entries = {e["unit"] for e in json.loads(plan(tmp_path, "services/kb-service/src/ops_kb/app.py")["mssql_jobs"])}
    # A new service with a store folder cannot be left out of the SQL Server run.
    with_store = {p.parents[2].name for p in (ROOT / "services").glob("*/src/*/store")}
    assert with_store and with_store <= entries and "packages" in entries, (with_store, entries)
    assert plan(tmp_path, "docs/guide/plugins.md")["mssql_jobs"] == "[]"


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


def test_a_queue_group_of_docs_or_tests_only_skips_the_use_case_shards(tmp_path: Path) -> None:
    """The pull request's own run already ran the use cases its diff picks; in the queue, a group that changes only
    docs, use-case scripts or tests spent four browser runners again for nothing. A group with any other file runs them,
    and a pull request's own run always does."""
    docs = ("docs/architecture/x.md", "docs/usecases/console/scripts/test-uc-1-ui.mjs", "README.md")
    tests = ("services/agents-service/tests/test_chat.py", "apps/console/src/a.test.tsx", "scripts/tests/test_x.py")
    mixed = ("docs/architecture/x.md", "services/agents-service/tests/test_chat.py", "services/kb-service/src/a.py")
    assert plan(tmp_path, *docs, event="merge_group")["usecases"] == "false"
    assert plan(tmp_path, *tests, event="merge_group")["usecases"] == "false"
    assert plan(tmp_path, *mixed, event="merge_group")["usecases"] == "true"
    # A page under a route named tests, and the use-case harness, are code the shards exercise.
    for code in ("apps/console/src/app/build/skills/[id]/tests/page.tsx", "docs/usecases/lib/runner.mjs"):
        assert plan(tmp_path, "docs/architecture/x.md", code, event="merge_group")["usecases"] == "true", code
    assert plan(tmp_path, *docs, event="pull_request")["usecases"] == "true"
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    assert "needs.plan.outputs.usecases == 'true'" in wf["usecases"]["if"]


def _copy_check_list(repo: Path) -> None:
    """ci-plan.sh reads the lint-imports paths from make/checks.mk, so a repo built around it holds that file."""
    (repo / "make").mkdir(exist_ok=True)
    (repo / "make" / "checks.mk").write_text((ROOT / "make" / "checks.mk").read_text())


def test_a_queue_group_that_moves_code_into_docs_still_runs_the_use_case_shards(tmp_path: Path) -> None:
    """With rename detection the diff named only the new path under docs/, so a moved module read as a docs change."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    _copy_check_list(repo)
    (repo / "scripts" / "ci-plan.sh").write_text((ROOT / "scripts" / "ci-plan.sh").read_text())
    (repo / "scripts" / "verify-changed.sh").write_text("#!/bin/sh\n")  # plans no service: only the diff is judged
    (repo / "scripts" / "verify-changed.sh").chmod(0o755)
    (repo / "apps" / "x").mkdir(parents=True)
    (repo / "apps" / "x" / "a.py").write_text("print('a module long enough to be seen as the same file')\n" * 5)
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q"], cwd=repo, check=True)
    subprocess.run([*git, "add", "-A"], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-qm", "base"], cwd=repo, check=True)
    (repo / "docs").mkdir()
    subprocess.run([*git, "mv", "apps/x/a.py", "docs/a.md"], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-qm", "move"], cwd=repo, check=True)
    out = subprocess.run(
        ["bash", "scripts/ci-plan.sh", "HEAD~1"],
        cwd=repo,
        env={**CLEAN_MAKE_ENV, "GITHUB_EVENT_NAME": "merge_group"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert "usecases=true" in out.stdout.splitlines(), out.stdout


def _pull_request_test_merge(tmp_path: Path, pr_file: str) -> tuple[Path, str]:
    """A repo shaped like a pull request's checkout: develop gained a Makefile change after the PR's base (A), and HEAD
    is the test merge of the PR's commit into develop's tip, first parent the tip. Returns (repo, A)."""
    repo = tmp_path / "repo"
    for name in ("ci-plan.sh", "verify-changed.sh"):
        (repo / "scripts").mkdir(parents=True, exist_ok=True)
        (repo / "scripts" / name).write_text((ROOT / "scripts" / name).read_text())
    (repo / "scripts" / "verify-changed.sh").chmod(0o755)
    _copy_check_list(repo)
    (repo / "make" / "python.mk").write_text("VERIFY_POOL = pool-a\n")
    (repo / "services" / "a-service").mkdir(parents=True)
    (repo / "services" / "a-service" / "Makefile").write_text("verify:\n\t@true\n")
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
