"""The one list of checks (make/checks.mk), by failure mode: a check added to one of the places that run checks and not
the others, so a pull request, `make verify` and pre-commit each pass a different set; a plan for a one-file change that
skips the checks job; and a pipeline job the standards name (staging that skips when the plan skipped a job, the
both-database store run, the release proof) that is missing or has the wrong trigger."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
# Under `make python-verify` (CI's repo job) the inner make would inherit the job's overrides, and under a half of
# `make checks` (CHECKS_PART) it would list that half alone.
CLEAN_ENV = {k: v for k, v in os.environ.items() if k not in ("MAKEFLAGS", "MFLAGS", "MAKELEVEL", "CHECKS_PART")}
CI: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
# PyYAML reads the bare key `on` as True.
TRIGGERS: dict[str, Any] = CI.get("on") or CI[True]


def make(*args: str) -> str:
    done = subprocess.run(["make", "-s", *args], cwd=ROOT, env=CLEAN_ENV, capture_output=True, text=True, check=True)
    return done.stdout


def listed() -> dict[str, str]:
    """Check name -> the command it runs, from `make checks-list`."""
    return dict(line.split("\t", 1) for line in make("checks-list").splitlines())


def plan(tmp_path: Path, *changed: str) -> dict[str, str]:
    listing = tmp_path / "changed.txt"
    listing.write_text("\n".join(changed) + "\n")
    out = subprocess.run(
        ["bash", "scripts/ci-plan.sh", str(listing)],
        cwd=ROOT,
        # The runner's own GITHUB_REF would make every plan full on an rc or hotfix branch.
        env={**CLEAN_ENV, "GITHUB_REF": ""},
        capture_output=True,
        text=True,
        check=True,
    )
    return dict(line.split("=", 1) for line in out.stdout.splitlines() if "=" in line)


# What `make verify`, CI's checks job and pre-commit ran before the list, and the checks the standards added.
REQUIRED = {
    "access-exceptions", "access-exceptions-commits", "access-exceptions-self-test", "portable-store",
    "cli-calls", "cli-calls-commits", "test-budget",
    "portable-store-commits", "config-literals", "config-literals-commits", "typed-boundaries", "isolation-markings",
    "isolation-sites", "store-inventory", "roles-matrix", "sbom", "k8s-base", "lint-imports", "sdk-drift",
    "changelog-entries", "console-standards", "known-traps", "downgrades", "token-lifetime", "cross-service",
    "standards", "service-standards", "service-standards-self-test", "typecheck-packages", "typecheck-models-service",
    "typecheck-documents-service", "typecheck-files-service", "typecheck-kb-service", "typecheck-agents-service",
    "second-copies", "second-copies-commits",
}  # fmt: skip


def test_every_listed_check_runs_when_make_checks_runs() -> None:
    commands = listed()
    assert set(commands) >= REQUIRED, f"missing from the list: {sorted(REQUIRED - set(commands))}"
    history = {name: command for name, command in commands.items() if name.endswith("-commits")}
    assert [name for name, command in history.items() if "--commits" not in command] == [], "reads no history"
    dry = make("-n", "checks")
    missing = [name for name, command in commands.items() if command not in dry]
    assert missing == [], f"`make checks` does not run {missing}"


def test_the_checks_job_runs_the_list_on_a_one_file_service_change(tmp_path: Path) -> None:
    p = plan(tmp_path, "services/kb-service/src/ops_kb/app.py")
    assert p["full"] == "false", p
    job = CI["jobs"]["checks"]
    # The job's own condition holds for a plan that is not full, and it runs the list, not a copy of it.
    assert "needs.plan.outputs.full != 'true'" in job["if"]
    assert "needs.plan.outputs.release == 'true'" in job["if"]
    assert "make -s checks CHECKS_PART=${{ matrix.half }}/2" in [step.get("run") for step in job["steps"]]
    assert job["steps"][1].get("with", {}).get("fetch-depth", 0) == 0 or job["steps"][0]["with"]["fetch-depth"] == 0
    assert any(step.get("with", {}).get("node") == "true" for step in job["steps"]), (
        "the SDK and console checks need node"
    )


def test_every_other_place_that_checks_runs_the_same_list(tmp_path: Path) -> None:
    # A full plan: the repo job's `checks` part runs python-checks, a piece of python-verify whose body calls the list.
    assert plan(tmp_path, "make/env.mk")["full"] == "true"
    assert (
        'checks\\ *) make -k python-lint python-checks CHECKS_PART="${PART#checks }"'
        in (ROOT / ".github/workflows/ci.yml").read_text()
    )
    assert "$(KEEP) $(MAKE) -s checks" in (ROOT / "make/python.mk").read_text()
    # What changed since a base, and the commit being made.
    assert "\nmake -s checks\n" in (ROOT / "scripts/verify-changed.sh").read_text()
    staged = (ROOT / "scripts/verify-staged.sh").read_text()
    assert "scripts/hook-checks.sh" in staged
    shared = (ROOT / "scripts/hook-checks.sh").read_text()
    assert "STAGED=1" in shared and "checks-push" in shared
    # The four checks that sat beside the list in pre-commit are on it, so no other place can skip them.
    assert "\ngate " not in staged and "gate()" not in staged
    # No check of the list is still written out beside it.
    for old in ("check_typed_boundaries.py --strict", "check_portable_store.py --strict", "lint-imports"):
        assert old not in (ROOT / "scripts/verify-changed.sh").read_text(), old


def test_every_job_that_runs_the_list_has_the_browser_the_list_needs() -> None:
    """The use-case runner's check (usecase-runner) drives Chromium. The repo job's `checks` part ran the list with no
    browser, so every full plan in the merge queue failed there while pull requests and develop stayed green."""
    # `make checks CHECKS=<name>` runs the entries it names alone (lint-imports needs no browser), not the list.
    runs_list = re.compile(r"make (-s )?checks(?!.*\bCHECKS=)(\s|$)|python-checks|python-verify")
    for name, job in CI["jobs"].items():
        steps = job.get("steps") or []
        if not any(runs_list.search(step.get("run") or "") for step in steps):
            continue
        setup = next(s for s in steps if s.get("uses") == "./.github/actions/setup")
        browser = str(setup.get("with", {}).get("browser", "false"))
        assert browser == "true" or "'checks'" in browser, f"job {name} runs the check list with browser {browser}"


def test_every_run_of_the_documents_suite_installs_its_reading_tools_the_same_way() -> None:
    """documents-service's tests fail, rather than skip, without pandoc and Tesseract, so every job that runs them asks
    the setup action for both, and the step it asks for installs both."""
    action = yaml.safe_load((ROOT / ".github/actions/setup/action.yml").read_text())["runs"]["steps"]
    install = next(s["run"] for s in action if "inputs.document_tools" in s.get("if", ""))
    assert {"pandoc", "tesseract-ocr"} <= set(install.split()), install
    full = yaml.safe_load((ROOT / ".github/workflows/verify-full.yml").read_text())
    for name, job in (("verify-full", full["jobs"]["part"]), ("ci service", CI["jobs"]["service"])):
        setup = next(s for s in job["steps"] if s.get("uses") == "./.github/actions/setup")
        asked = str(setup.get("with", {}).get("document_tools", "false"))
        assert asked == "true" or "documents-service" in asked, f"job {name} installs no reading tools: {asked}"
    for workflow in sorted((ROOT / ".github/workflows").glob("*.yml")):
        assert "tesseract-ocr" not in workflow.read_text(), (
            f"{workflow.name} installs them itself: use the setup action"
        )


def staged_names(tmp_path: Path, *paths: str) -> list[str]:
    """The checks `make checks STAGED=1` starts for these staged paths, with every tool replaced by `echo`."""
    staged = tmp_path / "staged.txt"
    staged.write_text("\n".join(paths) + "\n")
    out = make(
        "checks",
        "STAGED=1",
        f"STAGED_FILES={staged}",
        "PY=echo",
        "PYTEST=echo",
        "LINT_IMPORTS=echo",
        "PYRIGHT=echo",
        "PNPM=echo",
        "SDK_TS_BUILD=echo",
    )
    return [line.removeprefix("== ") for line in out.splitlines() if line.startswith("== ")]


def test_staged_runs_a_check_only_when_a_staged_path_can_change_it(tmp_path: Path) -> None:
    # A markdown file can hold an image the docs site must load, so only the image check starts for it.
    assert staged_names(tmp_path, "docs/guide/models.md") == ["md-images"]
    assert staged_names(tmp_path, "docs/guide/notes.txt") == []
    # A use case page is also linted, and the README holds the Deployed column, so its check starts too.
    assert set(staged_names(tmp_path, "docs/usecases/README.md")) == {"md-images", "usecase-lint", "usecase-deployed"}
    assert "usecase-runner" in staged_names(tmp_path, "docs/usecases/lib/deployed_guard.py")
    names = staged_names(tmp_path, "services/kb-service/src/ops_kb/app.py")
    assert {"typed-boundaries", "config-literals", "access-exceptions", "lint-imports"} <= set(names), names
    # A read of a team's table can sit outside a store folder.
    assert "team-reads" in names, names
    assert "sdk-drift" not in names and "changelog-entries" not in names, names
    # A migration, a test, a service module: each stages the checks that moved onto the list from verify-staged.sh.
    assert "downgrades" in staged_names(tmp_path, "services/kb-service/migrations/versions/0010_x.py")
    assert "token-lifetime" in staged_names(tmp_path, "services/kb-service/tests/test_a.py")
    assert {"cross-service", "standards", "service-standards"} <= set(
        staged_names(tmp_path, "services/files-service/src/ops_files/app.py")
    )
    # A history check can only change when a baseline file is staged.
    assert "config-literals-commits" not in names
    assert "config-literals-commits" in staged_names(tmp_path, "services/kb-service/config-literals-baseline.txt")


def test_types_are_checked_for_the_members_whose_files_are_staged(tmp_path: Path) -> None:
    """A test file's untyped helper reached CI because no check on the list type-checked tests."""
    only = staged_names(tmp_path, "packages/ops_service_kit/tests/test_x.py")
    assert [n for n in only if n.startswith("typecheck")] == ["typecheck-packages"], only
    one = staged_names(tmp_path, "services/models-service/tests/test_x.py")
    assert [n for n in one if n.startswith("typecheck")] == ["typecheck-models-service"], one
    assert not [n for n in staged_names(tmp_path, "docs/usecases/README.md") if n.startswith("typecheck")]


def test_staging_does_not_skip_when_the_plan_skipped_a_job() -> None:
    assert "!cancelled()" in CI["jobs"]["staging"]["if"]
    assert CI["jobs"]["staging"]["needs"] == ["plan", "ci-ok"]


def test_the_both_database_run_and_the_release_proof_are_required_with_their_triggers() -> None:
    jobs = CI["jobs"]
    assert {"store-mssql", "release-proof"} <= set(jobs["ci-ok"]["needs"])
    assert "pull_request" in TRIGGERS
    # The units ci-plan.sh's mssql_jobs picks; the run names SQL Server and fails on a skip.
    assert jobs["store-mssql"]["if"] == ("needs.plan.outputs.mssql == 'true' && needs.plan.outputs.heavy == 'true'")
    assert "./.github/actions/store-mssql" in [step.get("uses") for step in jobs["store-mssql"]["steps"]]
    action = yaml.safe_load((ROOT / ".github/actions/store-mssql/action.yml").read_text())
    steps = "\n".join(str(step.get("run", "")) for step in action["runs"]["steps"])
    assert "OPS_MSSQL_SERVER" in steps and "mssql/server:2025-latest@sha256:" in steps and "SKIPPED" in steps
    assert "jq -r '.packages[]' scripts/mssql-store-tests.json" in steps
    packages = json.loads((ROOT / "scripts/mssql-store-tests.json").read_text())["packages"]
    assert {"ops_store", "ops_identity"} <= set(packages)
    assert "SQL Server passed" in steps
    # A pull request into main is a release.
    proof_if = jobs["release-proof"]["if"]
    assert "github.event_name == 'pull_request'" in proof_if
    assert "github.base_ref == 'main'" in proof_if
    assert "needs.plan.outputs.release == 'true'" in proof_if
    release = "\n".join(str(step.get("run", "")) for step in jobs["release-proof"]["steps"])
    assert "make db-scripts-proof FROM=" in release and "make install-proof" in release


def test_no_workflow_deploys_production_until_the_owner_has_set_up_the_environment() -> None:
    """A workflow cannot see the `production` environment's reviewers or where the deploy token lives, so one that ran
    on a repository variable could deploy with no approval. It returns with a guard that reads the environment's rules
    (docs/deploy/fly-staging.md, "Production on GitHub")."""
    deploying = [
        path.name
        for path in (ROOT / ".github/workflows").glob("*.yml")
        if re.search(r"environment:\s*(name:\s*)?['\"]?production", path.read_text())
    ]
    assert deploying == [], deploying
    assert not (ROOT / ".github/workflows/deploy-prod.yml").exists()


# A test that walks the source of members it does not belong to: their own suite is not planned for a change there.
SCANS_SOURCE = re.compile(
    r"""["'](?:packages|services)/\*/src|SOURCES = \[["'](?:packages|services)/|\(ROOT / ["'][\w/-]+/src["']"""
)
TEST_FILES = ("packages/*/tests/**/test_*.py", "services/*/tests/**/test_*.py", "deploy/**/test_*.py")


def staged_checks() -> dict[str, tuple[re.Pattern[str], str]]:
    """Check name -> (paths that select it, command), of every check, from the recipe of `make checks STAGED=1`."""
    recipe = make("-n", "checks", "STAGED=1", "STAGED_FILES=none")
    step = re.compile(r"grep -qE '([^']*)'; then echo \"== ([\w-]+)\"; \S+ \S+ bash -c '([^']*)'")
    return {name: (re.compile(paths), command) for paths, name, command in step.findall(recipe)}


def test_a_test_that_reads_other_members_source_runs_when_that_source_changes() -> None:
    scans = sorted(
        str(path.relative_to(ROOT))
        for pattern in TEST_FILES
        for path in ROOT.glob(pattern)
        if SCANS_SOURCE.search(path.read_text(encoding="utf-8"))
    )
    assert "packages/ops_store/tests/test_team_reads.py" in scans, "the pattern no longer finds a known scan"
    checks = staged_checks()
    assert len(checks) > 50, f"only {len(checks)} checks read from the recipe"
    # It reads apps/, which SCANS_SOURCE does not look for.
    assert "test_connection_reasons_in_console.py" in checks["source-scans"][1]
    # A file in a package and one in a service that no test above belongs to.
    elsewhere = ("packages/ops_sources/src/ops_sources/x.py", "services/runner-service/src/ops_runner/x.py")
    unrun = [
        scan
        for scan in scans
        for changed in elsewhere
        if not any(scan in command and paths.search(changed) for paths, command in checks.values())
    ]
    assert unrun == [], f"add to a check in make/checks.mk: {sorted(set(unrun))}"


@pytest.mark.parametrize(
    ("check", "changed"),
    [
        ("source-scans", "packages/ops_sources/src/ops_sources/x.py"),
        ("source-scans", "services/runner-service/src/ops_runner/x.py"),
        ("source-scans", "apps/console/src/lib/types/x.ts"),
        ("source-scans", "sdk/python/src/ops_ai/_cli/x.py"),
        ("source-scans", "sdk/typescript/src/generated/platform.ts"),
        ("source-scans", "services/platform-service/openapi.json"),
        ("source-scans", "docs/architecture/migration/api-changes.md"),
        ("source-scans", ".importlinter"),
        ("source-scans", "builtin-plugins/x/tools.py"),
        ("source-scans", "plugins/x/tools.py"),
        ("source-scans", "scripts/x.py"),
        ("source-scans", "examples/x/run.py"),
        ("source-scans", "services/tools-service/tests/test_connection_reasons_in_console.py"),
        ("source-scans-listed", "packages/ops_sources/tests/test_x.py"),
        ("source-scans-listed", "services/runner-service/tests/unit/test_x.py"),
        ("source-scans-listed", "deploy/database/tests/test_x.py"),
        ("source-scans-listed", "make/checks.mk"),
        ("source-scans-listed", "scripts/tests/test_checks_list.py"),
    ],
)
def test_a_change_to_what_a_scan_reads_selects_its_check(check: str, changed: str) -> None:
    checks = staged_checks()
    assert check in checks, f"no check named {check}"
    assert checks[check][0].search(changed), f"{check} is not selected by {changed}"
