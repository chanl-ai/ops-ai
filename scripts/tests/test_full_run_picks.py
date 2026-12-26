"""The use cases a full run of develop picks, by failure mode: it looks only at the newest push, so what merged between
two full runs never runs on develop; a case red on the last full run is not run again and the next run is green without
it; no green run can be read and the narrow pick says nothing; the pick is over the limit and the newest merges' cases
are the ones left out; the workflow does not hand the plan's answer to the job."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import ci_clock  # noqa: E402  # pyright: ignore[reportMissingImports]
import ci_usecases  # noqa: E402  # pyright: ignore[reportMissingImports]

CI: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))


def git(repo: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(cmd, cwd=repo, env=env, capture_output=True, text=True, check=True).stdout.strip()


def develop(repo: Path) -> list[str]:
    """A develop with one green commit and three merges after it, each changing one area; the commits, oldest first."""
    shutil.copytree(ROOT / "scripts", repo / "scripts", ignore=shutil.ignore_patterns("tests", "__pycache__"))
    areas = {f"a{n}": f"uc-00{n}" for n in (1, 2, 3)}
    rules = [{"row": a, "globs": [f"services/{a}/**"], "usecases": [uc]} for a, uc in areas.items()]
    (repo / "scripts/agents/usecase_map.json").write_text(json.dumps({"ignore": [], "rules": rules}))
    rows = "".join(f"| {uc} | s | {a} | api | passing |\n" for a, uc in areas.items())
    files = {"docs/usecases/README.md": rows, "config/quarantine.json": '{"entries": []}'}
    files |= {f"docs/usecases/svc/scripts/test-{uc}-api.py": "" for uc in areas.values()}
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    git(repo, "init", "-q", "-b", "develop")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "green")
    shas = [git(repo, "rev-parse", "HEAD")]
    for area in areas:
        git(repo, "checkout", "-q", "-b", area)
        (repo / f"services/{area}").mkdir(parents=True)
        (repo / f"services/{area}/x.py").write_text("x = 1\n")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", area)
        git(repo, "checkout", "-q", "develop")
        git(repo, "merge", "-q", "--no-ff", "-m", f"merge {area}", area)
        shas.append(git(repo, "rev-parse", "HEAD"))
    return shas


def test_a_full_run_picks_what_every_merge_since_the_last_green_one_touched(tmp_path: Path) -> None:
    green, _, second, _ = develop(tmp_path)
    step = next(s for s in CI["jobs"]["usecases"]["steps"] if s.get("id") == "pick")
    out = tmp_path / "out"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
    env |= {
        "BASE_SHA": second,
        "USECASE_BASE": green,
        "USECASE_OWED": "",
        "FULL_RUN": "true",
        "GITHUB_OUTPUT": str(out),
    }
    script = step["run"].replace("${{ matrix.shard }}/$OF", "1/1")
    subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, check=True, capture_output=True)
    assert out.read_text().strip() == "ids=uc-001 uc-002 uc-003"
    # A case red on a full run since the base runs though nothing after that base touched it.
    out.write_text("")
    env |= {"USECASE_BASE": second, "USECASE_OWED": "uc-001"}
    subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, check=True, capture_output=True)
    assert out.read_text().strip() == "ids=uc-001 uc-003"
    assert step["env"]["USECASE_BASE"] == "${{ needs.plan.outputs.usecase_base }}"
    assert step["env"]["USECASE_OWED"] == "${{ needs.plan.outputs.usecase_owed }}"
    assert step["env"]["FULL_RUN"] == "${{ needs.plan.outputs.clock }}"


def test_the_newest_merges_cases_come_first(tmp_path: Path, monkeypatch) -> None:
    green, *_ = develop(tmp_path)
    monkeypatch.setattr(ci_usecases, "ROOT", tmp_path)
    mapping = json.loads((tmp_path / "scripts/agents/usecase_map.json").read_text())
    known = ["uc-001", "uc-002", "uc-003"]
    assert ci_usecases.newest_merges(green, "HEAD", mapping, known) == ["uc-003", "uc-002", "uc-001"]


def history(*runs: tuple[int, dict[str, str]]):
    """The API reads for develop push runs, newest first, as (id, job conclusions); a job's id is run * 100 + its
    place."""

    def read(path: str) -> dict[str, Any]:
        if "/jobs" in path:
            run = int(path.split("actions/runs/")[1].split("/", maxsplit=1)[0])
            jobs = next(j for i, j in runs if i == run)
            return {
                "jobs": [{"id": run * 100 + n, "name": k, "conclusion": v} for n, (k, v) in enumerate(jobs.items())]
            }
        return {
            "workflow_runs": [
                {"id": i, "created_at": f"2026-12-25T{i:02}:00:00Z", "head_sha": f"sha{i}", "status": "completed"}
                for i, _ in runs
            ]
        }

    return read


GREEN = {"full-run": "success", "ci-ok": "success"}
NOTHING = {"full-run": "skipped", "ci-ok": "skipped"}


def red(shard: str) -> dict[str, str]:
    return {"full-run": "success", "usecases (1)": shard, "ci-ok": "failure"}


def test_the_base_is_the_last_green_full_run_before_this_one_and_what_was_red_since_is_owed() -> None:
    logs = {
        801: "Z use cases: uc-948 uc-002 uc-003\nZ FAILED        uc-948  61s  l\nZ PASSED  uc-002  9s  l\n",
        601: "Z use cases: uc-007\nZ FAILED        uc-007:ui       12s  l\n",
        301: "Z use cases: uc-099\nZ FAILED        uc-099          12s  l\n",
    }
    # Run 9 is newer than run 8, the one asking (a re-run of an older commit's run); run 3 is older than the green one.
    read = history(
        (9, GREEN),
        (8, {"full-run": ""}),
        (7, NOTHING),
        (6, red("failure")),
        (5, GREEN),
        (3, red("failure")),
    )
    assert ci_clock.since(read, logs.__getitem__, current=8)[:2] == ("sha5", ["uc-007"])
    # A shard cut off before a case ended owes it too: uc-003 has no result line.
    read = history((9, {"full-run": ""}), (8, red("cancelled")), (5, GREEN))
    assert ci_clock.since(read, logs.__getitem__, current=9)[:2] == ("sha5", ["uc-003", "uc-948"])


def test_one_shard_log_that_cannot_be_read_keeps_the_reds_of_the_other_shards() -> None:
    jobs = {"full-run": "success", "usecases (1)": "failure", "usecases (2)": "failure", "ci-ok": "failure"}

    def log(job: int) -> str:
        if job == 601:
            raise OSError("api.github.com: timed out")
        return "Z use cases: uc-007\nZ FAILED        uc-007          12s  l\n"

    base, owed, why = ci_clock.since(history((9, {"full-run": ""}), (6, jobs), (5, GREEN)), log, current=9)
    assert (base, owed) == ("sha5", ["uc-007"]) and "timed out" in why, why


def test_no_green_full_run_to_compare_with_is_said_and_leaves_the_base_empty() -> None:
    base, owed, why = ci_clock.since(history((2, {"full-run": ""}), (1, NOTHING)), str, current=2)
    assert (base, owed) == ("", []) and "no green full run" in why

    def down(path: str) -> dict[str, Any]:
        raise OSError("api.github.com: timed out")

    base, owed, why = ci_clock.since(down, str, current=2)
    assert (base, owed) == ("", []) and "timed out" in why


def test_over_the_limit_a_full_run_keeps_the_owed_and_own_cases_then_the_newest_merges() -> None:
    chosen = [f"uc-{n}" for n in range(1, 9)]
    kept, why = ci_usecases.cap(chosen, ["uc-1"], limit=4, newest=["uc-7", "uc-2", "uc-8", "uc-3"])
    assert kept == ["uc-1", "uc-2", "uc-7", "uc-8"]
    assert why.startswith("8 use cases affected") and "4 left to the nightly" in why
    assert why.endswith(": uc-3 uc-4 uc-5 uc-6")


def test_the_plan_asks_once_and_only_on_a_full_run_of_develop() -> None:
    plan = CI["jobs"]["plan"]
    run = next(s for s in plan["steps"] if s.get("id") == "plan")["run"]
    assert 'if [ "$clock" = true ]; then python3 scripts/ci_clock.py since >> "$GITHUB_OUTPUT"; fi' in run
    for name in ("usecase_base", "usecase_owed"):
        assert plan["outputs"][name] == f"${{{{ steps.plan.outputs.{name} }}}}"


def test_a_case_is_owed_when_cut_off_between_two_of_its_layers_and_not_when_all_passed(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    monkeypatch.setattr(ci_usecases.usecase_batch, "run", lambda item, timeout: (item, 0, 0.0, 1.0, tmp_path / "x"))
    monkeypatch.setattr(ci_usecases.usecase_batch, "LOGS", tmp_path / "batch")
    ci_usecases.run_ids(["uc-005:api", "uc-005:ui"], 1, 1, held=set())
    whole = "Z use cases: uc-005\n" + capsys.readouterr().out
    # The log of a runner stopped after the first layer: everything printed but the second layer's result.
    cut = "".join(x for x in whole.splitlines(True) if not x.startswith("PASSED        uc-005:ui"))
    read = history((9, {"full-run": ""}), (8, red("cancelled")), (5, GREEN))
    assert ci_clock.since(read, lambda job: cut, current=9)[:2] == ("sha5", ["uc-005"])
    # The shard went red for another reason after both layers passed.
    assert ci_clock.since(read, lambda job: whole, current=9)[:2] == ("sha5", [])
