"""A pull request runs the use cases it frees from the skip list or whose script or page it edits, by failure mode: a
freed case is not picked; a script edit that lifts a skip is not planned; a page edit picks the wrong layers; a change
to neither plans them; more than one run fits are dropped in silence; a draft is picked; a freed layer runs with its
skip still in force; the workflow does not hand the plan's answer to the job; two cases that drive the console share a
runner, by the plan's count or by the slices; a case that does not drive it takes a runner of its own; a picked case is
in no slice or in two; a run that is not the change's own loses its four runners or its slicing."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ci_usecases  # pyright: ignore[reportMissingImports]
from test_ci_plan import _plan_step, _pull_request_test_merge, _runs, plan  # pyright: ignore[reportMissingImports]
from test_full_run_picks import CI, develop  # pyright: ignore[reportMissingImports]

# The files of the two pull requests that showed the gap.
NINE_FREED = [
    "config/quarantine.json",
    "deploy/fly/staging/mailbox_demo.py",
    "deploy/fly/tests/test_mailbox_demo_secret.py",
    "docs/usecases/README.md",
    "docs/usecases/agents-service/imap-mailbox-starts-a-workflow.md",
    "docs/usecases/agents-service/scripts/test-uc-192-api.py",
    "docs/usecases/console/advisor-helper-answers.md",
    "docs/usecases/console/scripts/test-uc-078-ui.mjs",
    "docs/usecases/platform-service/a-developer-calls-any-api-as.md",
    "docs/usecases/platform-service/scripts/test-uc-614-api.py",
    "docs/usecases/tools-service/scripts/test-uc-040-ui.mjs",
    "scripts/sample_team.py",
    "scripts/tests/test_sample_team.py",
]
STEP_INPUTS = [
    "apps/console/src/components/shared/detail-sheet.tsx",
    "docs/guide/edit-a-workflow-step.md",
    "docs/usecases/agents-service/scripts/test-uc-512-ui.mjs",
    "docs/usecases/agents-service/step-sheet-plain-words.md",
    "packages/ops_engine/src/ops_engine/node_types.py",
]
PAGE = "docs/usecases/knowledge/rerank-and-rewrite.md"


def _diff(monkeypatch, tmp_path: Path, paths: list[str], rows: dict[str, str], *lists: list[dict]) -> None:
    """A pull request changing `paths`, over a registry of `rows` (id: layers, or "layers | status") and a skip list
    that held the first of `lists` at the base and the second on the branch."""
    was, now = lists
    text = "".join(f"| {uc} | s | t | {row if '|' in row else row + ' | passing'} |\n" for uc, row in rows.items())
    (tmp_path / "README.md").write_text(text, encoding="utf-8")
    monkeypatch.setattr(ci_usecases, "REGISTRY", tmp_path / "README.md")
    monkeypatch.setattr(ci_usecases, "git_changed", lambda base, head: paths)
    monkeypatch.setattr(ci_usecases, "quarantine_data", lambda ref: {"entries": now if ref == "HEAD" else was})
    monkeypatch.setattr(ci_usecases.affected_usecases, "registry_text", lambda ref: text)


def _held(uc: str, **more: object) -> dict:
    return {"id": uc, "owner": "a", "expires": "2999-01-01", **more}


def _picked(capsys: pytest.CaptureFixture[str], shard: str = "1/1") -> list[str]:
    assert ci_usecases.main(["pick", "--own", "--base", "base", "--shard", shard]) == 0
    return capsys.readouterr().out.split()


def test_freed_and_edited_cases_are_picked_by_layer_and_a_draft_and_a_parked_one_are_not(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    rows = {"uc-040": "api, ui", "uc-078": "api, ui", "uc-192": "api", "uc-614": "api", "uc-900": "api, ui"}
    rows |= {"uc-901": "api | draft", "uc-902": "api"}
    was = [_held("uc-900"), _held("uc-901")]
    _diff(monkeypatch, tmp_path, NINE_FREED, rows, was, [_held("uc-902")])
    assert _picked(capsys) == ["uc-040:ui", "uc-078:ui", "uc-192", "uc-614", "uc-900"]


@pytest.mark.parametrize("event", ["pull_request", "merge_group"])
def test_a_script_edit_that_lifts_a_skip_plans_the_use_case_job_and_a_change_to_neither_does_not(
    tmp_path: Path, event: str
) -> None:
    edited = plan(tmp_path, *STEP_INPUTS, event=event)
    assert (_runs("usecases", edited), edited.get("usecases_own")) == (True, "true"), edited
    # A page alone is no code change, and still runs its own layers.
    page = plan(tmp_path, PAGE, event=event)
    assert (page["code"], _runs("usecases", page)) == ("false", True), page
    neither = plan(tmp_path, "services/kb-service/src/ops_kb/app.py", "docs/guide/plugins.md", event=event)
    assert (_runs("usecases", neither), neither.get("usecases_own")) == (False, "false"), neither
    # A few cases take one runner, so a pull request holds few of the jobs the queue is waiting for.
    assert (edited.get("usecase_shards"), edited.get("usecase_of")) == ("[1]", "1"), edited
    many = sorted(Path(ci_usecases.ROOT).glob("docs/usecases/*/scripts/test-uc-*-api.py"))[:80]
    wide = plan(tmp_path, *(p.relative_to(ci_usecases.ROOT).as_posix() for p in many), event=event)
    assert (wide.get("usecase_shards"), wide.get("usecase_of")) == ("[1,2,3,4]", "4"), wide


def _scripts(layer: str, count: int, *, bare: bool = False) -> list[str]:
    """The first `count` scripts of `layer` whose edit picks that layer alone: as `uc-N:layer`, or as a `bare` `uc-N`
    where the layer is the registry row's only one."""
    registry = ci_usecases.REGISTRY.read_text(encoding="utf-8")
    known, rows = ci_usecases.runnable(registry), ci_usecases.layers_of(registry)
    found: list[str] = []
    for script in sorted(ci_usecases.ROOT.glob(f"docs/usecases/*/scripts/test-uc-*-{layer}.*")):
        path = script.relative_to(ci_usecases.ROOT).as_posix()
        for uc in ci_usecases.own_layers([path], known):
            alone = rows[ci_usecases.quarantine.norm(uc)] == [layer]
            if alone == bare and ci_usecases.own_pick([path], known, {}) == [uc if bare else f"{uc}:{layer}"]:
                found.append(path)
    assert len(found) >= count, (layer, bare, found)
    return found[:count]


@pytest.mark.parametrize(("count", "bare", "runners"), [(2, False, "2"), (2, True, "2"), (5, False, "4")])
def test_each_case_that_drives_the_console_gets_a_runner_up_to_four(
    tmp_path: Path, count: int, bare: bool, runners: str
) -> None:
    p = plan(tmp_path, *_scripts("ui", count, bare=bare), event="pull_request")
    assert p["usecase_of"] == runners, p
    assert p["usecase_shards"] == f"[{','.join(str(n + 1) for n in range(int(runners)))}]", p


def test_a_case_that_does_not_drive_the_console_shares_a_runner_with_eleven_more(tmp_path: Path) -> None:
    # The page's row lists ui, and its edit runs sdk and cli alone.
    few = plan(tmp_path, *_scripts("ui", 1), *_scripts("api", 3), PAGE, event="pull_request")
    assert few["usecase_of"] == "1", few
    assert plan(tmp_path, *_scripts("api", 30), event="pull_request")["usecase_of"] == "3"


def test_cases_that_drive_the_console_are_in_different_slices_while_there_are_enough(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    freed = ["uc-1:api", "uc-2:ui", "uc-3:api", "uc-4:ui"]
    rows = {f"uc-{n}": "api, ui" for n in range(1, 5)}
    _diff(monkeypatch, tmp_path, ["config/quarantine.json"], rows, [_held(item) for item in freed], [])
    slices = [_picked(capsys, f"{i}/2") for i in (1, 2)]
    assert [sum(item.endswith(":ui") for item in items) for items in slices] == [1, 1], slices


def test_every_picked_case_is_in_exactly_one_slice(monkeypatch, tmp_path: Path, capsys) -> None:
    """More console cases than slices, by layer and bare, among cases that do not drive it and a story, which has no
    registry row."""
    feature = "packages/usecase-bdd/features/files/upload.feature"
    stories = ci_usecases.own_stories([feature], ci_usecases.ROOT)
    assert stories
    rows = {f"uc-{n}": "ui" if n % 2 else "api" for n in range(1, 12)} | {"uc-12": "api, ui"}
    was = [_held(uc) for uc in rows if uc != "uc-12"] + [_held("uc-12:ui")]
    _diff(monkeypatch, tmp_path, ["config/quarantine.json", feature], rows, was, [])
    held = [item for i in range(1, 5) for item in _picked(capsys, f"{i}/4")]
    assert sorted(held) == sorted([*(uc for uc in rows if uc != "uc-12"), "uc-12:ui", *stories])


def test_a_full_run_keeps_four_runners_however_few_cases_changed(tmp_path: Path) -> None:
    changed = _scripts("ui", 2)
    develop_push = plan(tmp_path, *changed, ref="refs/heads/develop", event="push")
    by_hand = plan(tmp_path, *changed, event="pull_request", full="true")
    for p in (develop_push, by_hand):
        assert (p["usecase_shards"], p["usecase_of"], p["usecases_own"]) == ("[1,2,3,4]", "4", "false"), p


def test_a_pick_that_is_not_the_changes_own_keeps_every_nth_case_in_a_slice(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    rows = {"uc-1": "api", "uc-2": "ui", "uc-3": "api", "uc-4": "ui"}
    _diff(monkeypatch, tmp_path, ["config/quarantine.json"], rows, [_held(uc) for uc in rows], [])
    assert ci_usecases.main(["pick", "--base", "base", "--shard", "2/2"]) == 0
    assert capsys.readouterr().out.split() == ["uc-2", "uc-4"]


def test_a_page_edit_picks_the_layers_the_page_runs(monkeypatch, tmp_path: Path, capsys) -> None:
    _diff(monkeypatch, tmp_path, [PAGE], {"uc-677": "api, sdk, cli, ui"}, [], [])
    assert _picked(capsys) == ["uc-677:sdk", "uc-677:cli"]


def test_more_freed_cases_than_one_run_fits_all_run_and_are_named(monkeypatch, tmp_path: Path, capsys) -> None:
    rows = {f"uc-{n}": "api" for n in range(900, 950)}
    _diff(monkeypatch, tmp_path, ["config/quarantine.json"], rows, [_held(uc) for uc in rows], [])
    assert ci_usecases.main(["pick", "--own", "--base", "base"]) == 0
    out = capsys.readouterr()
    assert out.out.split() == list(rows)
    assert "more than the 40" in out.err and "uc-949" in out.err, out.err


def test_a_freed_case_kept_when_touched_on_the_base_runs_without_that_hold(monkeypatch, tmp_path: Path) -> None:
    """The base's list still holds it and keeps it held on a touch; the branch removes the entry, so red is red."""
    kept = _held("uc-486", keep_when_touched=True, card="Layout")
    _diff(monkeypatch, tmp_path, ["config/quarantine.json"], {"uc-486": "api, ui"}, [kept], [])
    monkeypatch.setattr(ci_usecases.usecase_batch, "run", lambda item, timeout: (item, 1, 0.0, 0.0, tmp_path / "x"))
    monkeypatch.setattr(ci_usecases.usecase_batch, "LOGS", tmp_path / "batch")
    assert ci_usecases.main(["run", "--quarantine-ref", "base", "--base", "base", "uc-486"]) == 1


def test_the_job_is_told_to_pick_only_the_changes_own_cases(tmp_path: Path) -> None:
    job = CI["jobs"]["usecases"]
    step = next(s for s in job["steps"] if s.get("id") == "pick")
    assert step["env"].get("OWN") == "${{ needs.plan.outputs.usecases_own }}", step["env"]
    assert CI["jobs"]["plan"]["outputs"].get("usecases_own") == "${{ steps.plan.outputs.usecases_own }}"
    # With no count the step must fail, not run the first quarter and pass.
    assert step["env"].get("OF") == "${{ needs.plan.outputs.usecase_of }}", step["env"]
    assert CI["jobs"]["plan"]["outputs"].get("usecase_of") == "${{ steps.plan.outputs.usecase_of }}"
    assert '--shard "${{ matrix.shard }}/$OF"' in step["run"], step["run"]
    # The step on three merges, the last script alone edited since: the map's cases for the others are not picked.
    _, _, _, third = develop(tmp_path)
    (tmp_path / "docs/usecases/svc/scripts/test-uc-002-api.py").write_text("x = 1\n")
    (tmp_path / "services/a1/y.py").write_text("y = 1\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(tmp_path)]
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
    for args in (["add", "services", "docs"], ["commit", "-q", "-m", "edit"]):
        subprocess.run([*git, *args], env=clean, check=True, capture_output=True)
    out = tmp_path / "out"
    env = clean | {"BASE_SHA": third, "USECASE_BASE": "", "USECASE_OWED": "", "FULL_RUN": "", "OWN": "true"}
    script = step["run"].replace("${{ matrix.shard }}/$OF", "1/1")
    subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env | {"GITHUB_OUTPUT": str(out)}, check=True)
    assert out.read_text().strip() == "ids=uc-002"


def test_a_plan_whose_pick_fails_ends_the_plan_step_red(tmp_path: Path) -> None:
    """A step that ends green with no `usecases` line skips the job, so the change merges unrun."""
    repo, base = _pull_request_test_merge(tmp_path, "docs/usecases/a/scripts/test-uc-1-api.py")
    stubs = {"ci_trivial.py": "print('false')\n", "ci-own-base.sh": '#!/bin/sh\necho "$1"\n'}
    for name, body in stubs.items():
        (repo / "scripts" / name).write_text(body)
    for script in (repo / "scripts").iterdir():
        script.chmod(0o755)
    step = _plan_step()
    # The shells GitHub starts: with `shell: bash` a pipe fails on any command in it, without only on the last.
    shell = ["bash", "--noprofile", "--norc", "-eo", "pipefail"] if step.get("shell") == "bash" else ["bash", "-e"]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_", "CI_"))}
    env |= {"GITHUB_EVENT_NAME": "pull_request", "BASE_SHA": base, "GITHUB_OUTPUT": str(tmp_path / "out")}
    ends = {}
    for pick in ("print('uc-1')\n", "raise SystemExit(3)\n"):
        (repo / "scripts" / "ci_usecases.py").write_text(pick)
        done = subprocess.run([*shell, "-c", step["run"]], cwd=repo, env=env, capture_output=True, check=False)
        ends[pick] = done.returncode
    worked, failed = ends.values()
    assert worked == 0 and failed != 0, ends
