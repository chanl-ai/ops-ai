"""scripts/ci_run_cap.py, the limit of 3 CI runs per pull request, by failure mode: the fourth run starts anyway, a run
that never did anything uses up the allowance, the label does not lift the limit, runs from before the cap counted."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_run_cap
from ci_run_cap import LABEL, STEP, decide

AFTER = "2026-12-06T08:00:00Z"


def step(name: str, conclusion: str) -> dict[str, str]:
    return {"name": name, "status": "completed", "conclusion": conclusion}


def plan_job(cap: str) -> dict[str, Any]:
    """The plan job as the jobs API returns it (trimmed): the cap's own step is the third."""
    return {
        "name": "plan",
        "conclusion": "failure" if cap == "failure" else "success",
        "steps": [
            step("Set up job", "success"),
            step("Run actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", "success"),
            step(STEP, cap),
            step("Run ./.github/actions/setup", "skipped" if cap == "failure" else "success"),
            step("Complete job", "success"),
        ],
    }


def ran(run_id: int, created: str = AFTER, other: str = "success") -> dict[str, Any]:
    return {"id": run_id, "created_at": created, "jobs": [plan_job("success"), {"name": "checks", "conclusion": other}]}


def refused(run_id: int) -> dict[str, Any]:
    """Run 47570517775 of the cap's first week, trimmed: the cap step failed, release-gate skipped, and `ready`
    (`if: always()`) and `ci-ok` failed, so a rule that looks at the other jobs still counts it."""
    return {
        "id": run_id,
        "created_at": AFTER,
        "jobs": [
            plan_job("failure"),
            {"name": "release-gate", "conclusion": "skipped", "steps": []},
            {"name": "ready", "conclusion": "failure", "steps": [step("Ready for the queue", "failure")]},
            {"name": "ci-ok", "conclusion": "failure", "steps": [step("Complete job", "success")]},
        ],
    }


def draft(run_id: int) -> dict[str, Any]:
    """A draft pull request's run: the plan job is skipped, only ci-ok reports."""
    return {
        "id": run_id,
        "created_at": AFTER,
        "jobs": [{"name": "plan", "conclusion": "skipped", "steps": []}, {"name": "ci-ok", "steps": []}],
    }


def cancelled_before_start(run_id: int) -> dict[str, Any]:
    return {"id": run_id, "created_at": AFTER, "jobs": [{"name": "plan", "conclusion": "cancelled", "steps": []}]}


def test_the_third_run_is_allowed_the_fourth_refused_the_label_lifts_it_and_the_run_itself_is_not_counted() -> None:
    assert decide([ran(1), ran(2)], [], current=3) == (True, 3)
    assert decide([ran(1), ran(2), ran(3)], [], current=4) == (False, 4)
    assert decide([ran(1), ran(2), ran(3)], [LABEL], current=4) == (True, 4)
    assert decide([ran(1), ran(2), ran(3)], [], current=3) == (True, 3)


def pushed(run_id: int, head: str, changed: list[str] | None, **facts: Any) -> dict[str, Any]:
    """A finished run with the facts the cap reads about its push."""
    return ran(run_id) | {"status": "completed", "conclusion": "success", "head_sha": head, "changed": changed} | facts


NO_CODE = ["docs/x.html", "README.md", "config/pm/a.json"]
CODE = ["services/a.py"]


@pytest.mark.parametrize(
    "run",
    [
        draft(1),
        cancelled_before_start(1),
        refused(1),
        ran(1, created="2026-12-05T21:02:26Z"),
        pushed(1, "a", CODE, conclusion="cancelled"),
        pushed(1, "a", CODE, conclusion="skipped"),
        pushed(1, "a", CODE, develop_merge=True),
        pushed(1, "a", NO_CODE),
        pushed(1, "a", []),
        pushed(1, "b", CODE),
    ],
    ids=[
        "draft",
        "cancelled-before-start",
        "refused",
        "before-cap",
        "cancelled",
        "skipped",
        "develop-merge",
        "docs",
        "empty",
        "repeat-of-head",
    ],
)
def test_a_run_that_tested_no_pull_request_code_does_not_count(run: dict[str, Any]) -> None:
    """Each way a run used up the allowance without testing new code, and a repeat of a finished head."""
    assert decide([run, pushed(2, "b", CODE)], [], current=3) == (True, 2)


@pytest.mark.parametrize(
    "run",
    [
        pushed(1, "a", CODE),
        pushed(1, "a", ["Makefile"]),
        pushed(1, "a", CODE, conclusion="failure"),
        pushed(1, "a", CODE, conclusion="timed_out"),
        pushed(1, "a", None),
        pushed(1, "a", ["docs/usecases/x/test.mjs"]),
    ],
    ids=["code", "makefile", "failed", "timed-out", "unknown", "usecase-script"],
)
def test_a_finished_run_that_pushed_code_or_whose_push_is_unknown_counts(run: dict[str, Any]) -> None:
    """A conservative count: an unknown conclusion, an unknown push and a use-case script are code."""
    assert decide([run], [], current=2) == (True, 2)


class FakeGh:
    """The API the cap calls, by path prefix; an Exception value is a failing call."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers

    def __call__(self, path: str) -> Any:
        for prefix, answer in self.answers.items():
            if prefix in path:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError(f"unexpected call {path}")


FAIL = subprocess.CalledProcessError(1, "gh")


def listed(*heads: str, conclusions: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    return [
        ran(i + 1, created=f"2026-12-06T{i:02d}:00:00Z")
        | {"head_sha": h, "status": "completed", "conclusion": (conclusions + ("success",) * 9)[i]}
        for i, h in enumerate(heads)
    ]


def counted(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any], *heads: str, conclusions: tuple[str, ...] = ()
) -> int:
    runs = listed(*heads, conclusions=conclusions)
    monkeypatch.setattr(ci_run_cap, "_gh", FakeGh(answers))
    ci_run_cap._enrich("o/r", 7, runs)
    return decide(runs, [], current=99)[1] - 1


def files(*names: str) -> dict[str, Any]:
    return {"files": [{"filename": n} for n in names]}


def test_six_code_pushes_each_cancelled_by_a_docs_push_are_judged_from_the_last_finished_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A push is judged from the last head CI finished on, so the code of a cancelled run is not lost."""
    heads = ["h0"] + [f"{kind}{i}" for i in range(1, 7) for kind in "cd"]
    conclusions = ("success",) + ("cancelled", "success") * 6
    answers: dict[str, Any] = {"/pulls/": [{"filename": "services/a.py"}], "/commits/": {"parents": [{"sha": "x"}]}}
    for i in range(1, 7):
        before = "h0" if i == 1 else f"d{i - 1}"
        answers[f"/compare/{before}...d{i}"] = files("services/a.py", "docs/a.md")  # the cancelled run's code is in it
        answers[f"/compare/c{i}...d{i}"] = files("docs/a.md")  # judged from the cancelled head, it looks docs-only
    assert counted(monkeypatch, answers, *heads, conclusions=conclusions) == 7


@pytest.mark.parametrize(
    ("parents", "state", "expected"),
    [
        ([{"sha": "h0"}, {"sha": "dev"}], "behind", 1),
        ([{"sha": "h0"}, {"sha": "dev"}], "identical", 1),
        ([{"sha": "h0"}, {"sha": "dev"}], "diverged", 2),
        ([{"sha": "own"}, {"sha": "dev"}], "behind", 2),
        ([{"sha": "h0"}], "behind", 2),
    ],
    ids=["behind", "identical", "second-parent-not-develop", "brings-own-commits", "not-a-merge"],
)
def test_a_merge_of_develop_counts_only_when_it_brings_nothing_of_the_pull_requests_own(
    monkeypatch: pytest.MonkeyPatch, parents: list[dict[str, str]], state: str, expected: int
) -> None:
    """Merge detection: two parents, first is the head CI finished on, second is part of develop."""
    answers = {
        "/pulls/": [{"filename": "services/a.py"}],
        "/commits/": {"parents": parents},
        "/compare/develop": {"status": state},
        "/compare/h0": files("services/a.py"),
    }
    assert counted(monkeypatch, answers, "h0", "h1") == expected


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        ({"/compare/h0": files("docs/a.md")}, 1),
        ({"/compare/h0": files("services/a.py")}, 2),
        ({"/compare/h0": files(*["docs/a.md"] * 300)}, 2),
        ({"/compare/h0": {}}, 2),
        ({"/compare/h0": FAIL}, 2),
        ({"/commits/": FAIL}, 2),
        ({"/pulls/": FAIL, "/compare/h0": files("docs/a.md")}, 1),
    ],
    ids=[
        "docs-only",
        "code",
        "300-files-may-hide-code",
        "no-files-field",
        "compare-fails",
        "commit-fails",
        "pull-files-fail-after-first",
    ],
)
def test_what_the_push_changed_decides_and_an_api_failure_counts_the_run(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any], expected: int
) -> None:
    """Compare mapping, the 300-file guard and each failing call."""
    base = {"/pulls/": [{"filename": "services/a.py"}], "/commits/": {"parents": [{"sha": "x"}]}}
    assert counted(monkeypatch, base | answers, "h0", "h1") == expected


@pytest.mark.parametrize(
    ("pull_files", "expected"),
    [
        ([{"filename": "docs/a.md"}], 0),
        ([{"filename": "services/a.py"}], 1),
        ([{"filename": "docs/a.md"}] * 100, 1),
        (FAIL, 1),
    ],
    ids=["docs-only", "code", "100-files-may-hide-code", "fails"],
)
def test_the_first_run_is_judged_by_the_pull_requests_own_files(
    monkeypatch: pytest.MonkeyPatch, pull_files: Any, expected: int
) -> None:
    """The branch's first run has no earlier head: the 100-file guard and the failing call."""
    assert counted(monkeypatch, {"/pulls/": pull_files}, "h0") == expected


def test_the_cap_and_ci_plan_agree_on_what_is_not_code() -> None:
    """Two places define it; the patterns in ci-plan.sh's `code` flag must be the cap's."""
    plan = (Path(__file__).resolve().parents[1] / "ci-plan.sh").read_text()
    assert ci_run_cap.DOCS in plan and ci_run_cap.USECASE_CODE in plan


def run_listing(ids: range, created: str = AFTER) -> dict[str, Any]:
    return {
        "workflow_runs": [
            {
                "id": i,
                "created_at": created,
                "status": "completed",
                "conclusion": "success",
                "head_sha": f"h{i}",
                "pull_requests": [{"number": 7}],
            }
            for i in ids
        ]
    }


def test_main_pages_until_a_short_page_and_refuses_the_fourth_with_an_error_annotation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key, value in {"GITHUB_REPOSITORY": "o/r", "PR": "7", "BRANCH": "b", "RUN_ID": "9"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(ci_run_cap, "PAGE", 2)
    asked: list[str] = []

    def fake_gh(path: str) -> object:
        asked.append(path)
        if "/labels" in path:
            return []
        if "/pulls/" in path:
            return [{"filename": "services/a.py"}]
        if "/compare/" in path:
            return {"files": [{"filename": "services/a.py"}]}
        if "/commits/" in path:
            return {"parents": [{"sha": "p"}]}
        if path.endswith("/jobs?per_page=100"):
            return {"jobs": [plan_job("success")]}
        page = int(path.rsplit("page=", 1)[1])
        # Page 1 is full, page 2 is short (one run), page 3 must never be asked for.
        return {1: run_listing(range(1, 3)), 2: run_listing(range(3, 4))}[page]

    monkeypatch.setattr(ci_run_cap, "_gh", fake_gh)
    assert ci_run_cap.main() == 1
    assert capsys.readouterr().out.startswith("::error title=CI run limit::this is CI run 4 on #7; the limit is 3.")
    assert not [a for a in asked if a.endswith("page=3")]


def main_with_jobs_failing_for(monkeypatch: pytest.MonkeyPatch, listing: dict[str, Any], unreadable: int) -> int:
    """main() against a faked GitHub in which the jobs call of run `unreadable` fails and every other call answers."""
    for key, value in {"GITHUB_REPOSITORY": "o/r", "PR": "7", "BRANCH": "b", "RUN_ID": "9"}.items():
        monkeypatch.setenv(key, value)

    def fake_gh(path: str) -> object:
        if "/labels" in path:
            return []
        if "/pulls/" in path:
            return [{"filename": "services/a.py"}]
        if "/compare/" in path:
            return {"files": [{"filename": "services/a.py"}]}
        if "/commits/" in path:
            return {"parents": [{"sha": "p"}]}
        if path.endswith("/jobs?per_page=100"):
            if f"/runs/{unreadable}/jobs" in path:
                raise subprocess.CalledProcessError(1, "gh", stderr="HTTP 502")
            return {"jobs": [plan_job("success")]}
        return listing

    monkeypatch.setattr(ci_run_cap, "_gh", fake_gh)
    return ci_run_cap.main()


def test_a_finished_run_whose_jobs_cannot_be_read_counts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The rule at the top of ci_run_cap.py: a fact the API does not give counts the run. Skipping the run lets the
    fourth CI run start."""
    assert main_with_jobs_failing_for(monkeypatch, run_listing(range(1, 4)), unreadable=2) == 1
    assert capsys.readouterr().out.startswith("::error title=CI run limit::this is CI run 4 on #7; the limit is 3.")


def test_a_cancelled_run_with_unreadable_jobs_does_not_stop_the_plan_job(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run list already says the run was cancelled, so its jobs are never needed and a failing jobs call for it
    must not fail the plan job."""
    listing = run_listing(range(1, 2))
    listing["workflow_runs"][0]["conclusion"] = "cancelled"
    assert main_with_jobs_failing_for(monkeypatch, listing, unreadable=1) == 0
    assert capsys.readouterr().out.strip() == "ci run cap: run 1 on #7"


def test_the_plan_job_has_a_step_named_exactly_as_the_cap_counts() -> None:
    workflow = yaml.safe_load((Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml").read_text())
    assert STEP in [s.get("name") for s in workflow["jobs"]["plan"]["steps"]]
