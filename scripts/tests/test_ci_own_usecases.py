"""A pull request runs the use cases it frees from the skip list or whose script or page it edits, by failure mode: a
freed case is not picked; a script edit that lifts a skip is not planned; a page edit picks the wrong layers; a change
to neither plans them; more than one run fits are dropped in silence; a draft is picked; a freed layer runs with its
skip still in force; the workflow does not hand the plan's answer to the job; a shared helper's edit picks none of the
layers that import it, or others; a layer that reaches the helper through another file is missed; a helper most cases
use fills the run, or is left to the nightly in silence, or takes the rest of the diff's pick with it; a case reached
only through a helper loses its quarantine hold; two cases that drive the console share a runner, by the plan's count
or by the slices; a case that does not drive it takes a runner of its own; a picked case is in no slice or in two; a
run that is not the change's own loses its four runners or its slicing."""

from __future__ import annotations

import os
import re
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


def _tree(monkeypatch, tmp_path: Path, files: dict[str, str]) -> None:
    """Fake helpers and scripts, by path under docs/usecases, as the repository `pick` reads."""
    for name, text in files.items():
        path = tmp_path / "docs/usecases" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(ci_usecases, "ROOT", tmp_path)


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


@pytest.mark.parametrize(
    ("helper", "picked"), [("ledger.py", ["uc-1:api", "uc-2"]), ("ledger.mjs", ["uc-1:ui", "uc-3"])]
)
def test_a_helper_edit_picks_only_the_layers_that_import_it(
    monkeypatch, tmp_path: Path, capsys, helper: str, picked: list[str]
) -> None:
    files = {
        "lib/ledger.py": "",
        "lib/ledger.mjs": "",
        "a/scripts/test-uc-1-api.py": "from ledger import post\n",
        "a/scripts/test-uc-1-ui.mjs": "import { post } from '../../lib/ledger.mjs';\n",
        "b/scripts/test-uc-2-api.py": "import ledger\n",
        "b/scripts/test-uc-3-ui.mjs": "import {\n  post,\n  read,\n} from '../../lib/ledger.mjs';\n",
        # A longer name and a comment are not an import of the helper.
        "b/scripts/test-uc-4-api.py": "import ledger_book  # not ledger.py\n",
        "b/scripts/test-uc-4-ui.mjs": "// not ledger.mjs\nimport { x } from '../../lib/ledger_book.mjs';\n",
    }
    _tree(monkeypatch, tmp_path, files)
    rows = {"uc-1": "api, ui", "uc-2": "api", "uc-3": "ui", "uc-4": "api, ui"}
    _diff(monkeypatch, tmp_path, [f"docs/usecases/lib/{helper}"], rows, [], [])
    assert _picked(capsys) == picked


def test_a_layer_that_reaches_a_helper_through_another_file_is_picked(monkeypatch, tmp_path: Path, capsys) -> None:
    files = {
        "lib/ledger.py": "",
        "lib/ledger.mjs": "",
        "lib/stack.py": "from ledger import post\n",
        "lib/walk.mjs": "import { post } from './ledger.mjs';\n",
        "a/scripts/desk.py": "import ledger\n",
        "a/scripts/test-uc-1-api.py": "from stack import up\n",
        "a/scripts/test-uc-2-api.py": "from desk import rows\n",
        "a/scripts/test-uc-3-ui.mjs": "import { walk } from '../../lib/walk.mjs';\n",
        # Started by its file name, straight and by another helper.
        "b/scripts/test-uc-4-ui.mjs": "spawn('python', [join(ROOT, 'docs/usecases/lib/ledger.py')]);\n",
        "lib/recipe.py": 'START = HERE / "walk.mjs"\n',
        "b/scripts/test-uc-5-api.py": "from recipe import START\n",
        "a/scripts/test-uc-6-api.py": "import ledger\n",
    }
    _tree(monkeypatch, tmp_path, files)
    changed = ["docs/usecases/lib/ledger.py", "docs/usecases/lib/ledger.mjs"]
    rows = {f"uc-{n}": "api, ui" for n in range(1, 6)} | {"uc-6": "api, ui | draft"}
    _diff(monkeypatch, tmp_path, changed, rows, [], [])
    assert _picked(capsys) == ["uc-1:api", "uc-2:api", "uc-3:ui", "uc-4:ui", "uc-5:api"]


def test_a_helper_more_than_twelve_cases_reach_is_named_and_left_to_the_nightly(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    """The limit counts use cases, not scripts: twelve with two layers each still run."""
    few = [f"uc-{n}" for n in range(1, 13)]
    many = [f"uc-{n}" for n in range(12, 25)]
    files = {"lib/small.py": "", "lib/wide.py": "", "lib/alone.py": ""}
    files |= {f"a/scripts/test-{uc}-{layer}.py": "import small\n" for uc in few for layer in ("api", "sdk")}
    files |= {f"a/scripts/test-{uc}-cli.py": "import wide\n" for uc in many}
    _tree(monkeypatch, tmp_path, files)
    changed = [f"docs/usecases/{name}" for name in ("lib/small.py", "lib/wide.py", "a/scripts/test-uc-24-cli.py")]
    changed.append("docs/usecases/lib/alone.py")
    rows = dict.fromkeys(few, "api, sdk") | dict.fromkeys(many, "cli") | {"uc-12": "api, sdk, cli"}
    _diff(monkeypatch, tmp_path, changed, rows, [], [])
    assert ci_usecases.main(["pick", "--own", "--base", "base"]) == 0
    out = capsys.readouterr()
    assert out.out.split() == [*few[:-1], "uc-12:api", "uc-12:sdk", "uc-24"]
    named = [line for line in out.err.splitlines() if "wide.py" in line]
    assert len(named) == 1 and re.search(r"\b13\b", named[0]) and "nightly" in named[0], out.err
    assert "small.py" not in out.err, out.err
    # A helper no case reads is said too, once, so an empty pick is not taken for a checked one.
    assert len([line for line in out.err.splitlines() if "alone.py" in line]) == 1, out.err


def test_a_case_reached_only_through_a_helper_keeps_its_hold(monkeypatch, tmp_path: Path) -> None:
    """A guard on the pick's reach staying out of what `run` lifts: a red the base already holds stays held."""
    _tree(monkeypatch, tmp_path, {"lib/ledger.py": "", "a/scripts/test-uc-1-api.py": "import ledger\n"})
    helper, held = "docs/usecases/lib/ledger.py", [_held("uc-1")]
    _diff(monkeypatch, tmp_path, [helper], {"uc-1": "api"}, held, held)
    monkeypatch.setattr(ci_usecases.usecase_batch, "run", lambda item, timeout: (item, 1, 0.0, 0.0, tmp_path / "x"))
    monkeypatch.setattr(ci_usecases.usecase_batch, "LOGS", tmp_path / "batch")
    assert ci_usecases.own_layers([helper], ["uc-1"], tmp_path) == {}
    assert ci_usecases.main(["run", "--quarantine-ref", "base", "--base", "base", "uc-1"]) == 0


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
