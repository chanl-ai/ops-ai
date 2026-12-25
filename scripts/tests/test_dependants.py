"""A package change runs what depends on it, not the whole suite, by failure mode: a dependant reached only
through another package is skipped; a package nothing depends on still forces a full run; a changed directory that is
no workspace member is skipped instead of running everything."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dependants import dependants  # pyright: ignore[reportMissingImports]

ROOT = Path(__file__).resolve().parents[2]


def test_a_package_reaches_the_services_that_use_it_through_other_packages() -> None:
    reached, unknown = dependants(["packages/ops_agent_kernel"])
    # tools-service lists ops-agent-kernel itself; agents-service also reaches it through ops_engine.
    assert {"packages/ops_engine", "services/agents-service", "services/tools-service"} <= set(reached)
    assert "services/platform-service" not in reached and not unknown


def test_direct_stops_at_the_members_that_list_the_package_themselves() -> None:
    # runner-service reaches ops_store only through another package; the push check leaves it to the full run.
    direct, _ = dependants(["packages/ops_store"], direct=True)
    reached, _ = dependants(["packages/ops_store"])
    assert "services/runner-service" in reached and "services/runner-service" not in direct
    assert {"packages/ops_store", "services/agents-service"} <= set(direct)


def test_a_directory_that_is_no_member_is_named_unknown() -> None:
    reached, unknown = dependants(["packages/usecase-runner", "packages/ops_signin"])
    assert unknown == ["packages/usecase-runner"] and reached == [
        "packages/ops_signin",
        "services/mono",
        "services/platform-service",
    ]


def plan(tmp_path: Path, *changed: str, depth: str = "", show: str = "1") -> str:
    listed = tmp_path / "changed.txt"
    listed.write_text("\n".join(changed) + "\n", encoding="utf-8")
    out = subprocess.run(
        ["bash", "scripts/verify-changed.sh", str(listed)],
        cwd=ROOT,
        env={**os.environ, "VERIFY_CHANGED_PLAN": show, "VERIFY_CHANGED_DEPTH": depth},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return next(line for line in out.splitlines() if line.startswith(("plan:", "jobs:")))


SIGNIN, STORE = "packages/ops_signin/src/ops_signin/__init__.py", "packages/ops_store/src/ops_store/__init__.py"


@pytest.mark.parametrize(
    ("changed", "depth", "show", "expected"),
    [
        # A package change plans its dependants, not the full suite.
        (SIGNIN, "", "1", "plan: packages [packages/ops_signin] services [mono platform-service]"),
        (
            "services/tools-service/scripts/reimport_bank_module.py",
            "direct",
            "1",
            "plan: packages [] services [tools-service]",
        ),
        # A job list built from a failing substitution started nothing, and the run still ended green.
        ("services/tools-service/src/ops_tools/app.py", "", "jobs", "jobs: mono tools-service"),
        # services/mono starts every Python service's entry module but the runner's.
        ("services/runner-service/src/ops_runner/app.py", "", "jobs", "jobs: runner-service"),
        (SIGNIN, "direct", "jobs", "jobs: platform-service ops_signin"),
        # A package that is no workspace member still runs everything.
        ("packages/ops_not_a_member/src/x.py", "", "1", "plan: full"),
    ],
    ids=["package", "service-only", "service-source", "runner-source", "jobs-direct", "unknown-package"],
)
def test_a_change_plans_and_starts_exactly_the_suites_that_depend_on_it(
    tmp_path: Path, changed: str, depth: str, show: str, expected: str
) -> None:
    assert plan(tmp_path, changed, depth=depth, show=show) == expected


def test_the_push_depth_plans_only_direct_dependants(tmp_path: Path) -> None:
    pushed = plan(tmp_path, STORE, depth="direct")
    assert "agents-service" in pushed and "runner-service" not in pushed, pushed
