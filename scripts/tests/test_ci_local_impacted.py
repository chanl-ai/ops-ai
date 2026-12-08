"""ci-local runs only what the change touches: a one-service change selects that service's tests and no other's; a
change that selects nothing says so and keeps only the policy checks; an unsure pick says so in the note."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ci_local import Job, apply_impacted  # pyright: ignore[reportMissingImports]


def planned() -> list[Job]:
    return [
        Job("checks", "checks", commands=["make -s checks"]),
        Job("service", "service: kb-service verify", commands=["make python-verify"]),
        Job("service", "service: tools-service verify", commands=["make python-verify"]),
    ]


def test_a_change_to_one_service_selects_only_that_services_tests() -> None:
    jobs, note = apply_impacted(planned(), ["services/kb-service/src/ops_kb/files.py"], "origin/develop")
    commands = [c for j in jobs for c in j.commands]
    assert [j.name for j in jobs] == ["checks", "impacted"]
    assert any("test-impacted" in c for c in commands) and not any("tools-service" in c for c in commands)
    assert "kb-service" in note and "tools-service" not in note


def test_a_change_that_selects_nothing_says_so_and_runs_the_policy_checks_only() -> None:
    jobs, note = apply_impacted(planned(), ["docs/guide/readme-only.md"], "origin/develop")
    assert [j.name for j in jobs] == ["checks"]
    assert "no test is affected" in note and "policy checks only" in note


def test_an_unsure_pick_is_printed_and_says_every_python_test() -> None:
    _, note = apply_impacted(planned(), ["builtin-plugins/ops_plugin_confluence/pages.py"], "origin/develop")
    assert "unsure" in note and "every Python test" in note and "every test" not in note, note
