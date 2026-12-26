"""A pull request runs the use cases it frees from the skip list or whose script or page it edits, by failure mode: a
freed case is not picked; a script edit that lifts a skip is not planned; a page edit picks the wrong layers; a change
to neither plans them; more than one run fits are dropped in silence; a draft is picked; a freed layer runs with its
skip still in force; the workflow does not hand the plan's answer to the job; a shared helper's edit picks none of the
layers that import it, or others; a layer that reaches the helper through another file is missed; a helper most cases
use fills the run, or is left to the nightly in silence, or takes the rest of the diff's pick with it; a case reached
only through a helper loses its quarantine hold; a case the index adds, takes out of draft or gives a layer is not
picked, or an index row that adds nothing to run is; a run with no base passes over a changed index in silence; the
plan does not turn the job on for the index alone."""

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
from test_full_run_picks import CI, develop, git  # pyright: ignore[reportMissingImports]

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
INDEX = "docs/usecases/README.md"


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


def _picked(capsys: pytest.CaptureFixture[str]) -> list[str]:
    assert ci_usecases.main(["pick", "--own", "--base", "base"]) == 0
    return capsys.readouterr().out.split()


def _index(
    monkeypatch,
    tmp_path: Path,
    was: dict[str, str],
    now: dict[str, str],
    *lists: list[dict],
    also: tuple[str, ...] = (),
) -> None:
    """A pull request that turns the index rows `was` into `now`, and rewords the title and service of every row, so a
    row the test does not expect is one whose words alone changed. `also` names the other paths it changes."""
    lists = lists or ([], [])
    _diff(monkeypatch, tmp_path, [], was, *lists)
    base = (tmp_path / "README.md").read_text(encoding="utf-8").replace("| s | t |", "| old service | old title |")
    _diff(monkeypatch, tmp_path, [INDEX, *also], now, *lists)
    head = (tmp_path / "README.md").read_text(encoding="utf-8")
    monkeypatch.setattr(ci_usecases.affected_usecases, "registry_text", lambda ref: head if ref == "HEAD" else base)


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


def test_a_new_row_and_one_that_starts_to_run_are_picked_whole(monkeypatch, tmp_path: Path, capsys) -> None:
    was = {"uc-040": "api, ui | draft", "uc-901": "api, sdk | page", "uc-902": "api | retired", "uc-903": "api"}
    now = {"uc-040": "api, ui", "uc-901": "api, sdk | current", "uc-902": "api, cli", "uc-903": "api"}
    now |= {"uc-904": "api, cli", "uc-tools-12": "sdk"}
    _index(monkeypatch, tmp_path, was, now)
    assert _picked(capsys) == ["uc-040", "uc-901", "uc-902", "uc-904", "uc-tools-12"]


def test_a_row_that_gains_layers_is_picked_for_those_alone_and_once_with_its_edited_page(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    was = {"uc-040": "api", "uc-677": "api, sdk, cli", "uc-901": "api, sdk"}
    # uc-901 loses a layer as it gains one; uc-677's edited page runs its sdk and cli layers.
    now = {"uc-040": "api, cli, ui", "uc-677": "api, sdk, cli, ui", "uc-901": "api, ui"}
    _index(monkeypatch, tmp_path, was, now, also=(PAGE,))
    assert _picked(capsys) == ["uc-040:cli", "uc-040:ui", "uc-677:sdk", "uc-677:cli", "uc-677:ui", "uc-901:ui"]


def test_a_row_that_adds_nothing_to_run_is_not_picked(monkeypatch, tmp_path: Path, capsys) -> None:
    """Of the last three rows, which the new skip list holds in whole or in part, only the layer it leaves free runs."""
    was = {"uc-040": "api, ui", "uc-901": "api, sdk, ui", "uc-902": "api, ui", "uc-903": "api"}
    now = {"uc-040": "api, ui | current", "uc-901": "api, ui", "uc-902": "ui, api", "uc-903": "api, ui | draft"}
    was |= {"uc-041": "api, ui | draft", "uc-905": "api"}
    now |= {"uc-041": "api, ui", "uc-905": "api, ui", "uc-906": "api, ui"}
    held = [_held("uc-41"), _held("uc-905:ui"), _held("uc-906:ui")]
    _index(monkeypatch, tmp_path, was, now, [], held, also=("config/quarantine.json",))
    assert _picked(capsys) == ["uc-906:api"]


def test_a_list_of_paths_picks_nothing_for_a_changed_index_and_says_so(monkeypatch, tmp_path: Path, capsys) -> None:
    _index(monkeypatch, tmp_path, {"uc-040": "api"}, {"uc-040": "api, ui", "uc-901": "api"})
    listed = tmp_path / "changed.txt"
    said = {}
    for path in (INDEX, "docs/guide/plugins.md"):
        listed.write_text(f"{path}\n", encoding="utf-8")
        assert ci_usecases.main(["pick", "--own", "--paths", str(listed)]) == 0
        out = capsys.readouterr()
        assert out.out == "", out.out
        said[path] = len([line for line in out.err.splitlines() if INDEX in line])
    assert said == {INDEX: 1, "docs/guide/plugins.md": 0}


def test_a_change_to_the_index_alone_plans_the_job_when_a_case_gains_a_layer(tmp_path: Path) -> None:
    """scripts/ci-plan.sh on a real repository, its HEAD the merge CI checks out."""
    develop(tmp_path)
    # What the plan reads besides the scripts.
    files = {"make/python.mk": "VERIFY_POOL = pool-a\n", "config/ci-cache-settings.json": "{}\n"}
    files |= {"services/a-service/Makefile": "verify:\n\t@true\n"}
    files |= {"services/a-service/pyproject.toml": '[project]\nname = "ops-a-service"\n'}
    files |= {"pyproject.toml": '[tool.uv.workspace]\nmembers = ["services/a-service"]\n'}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "plan files")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_", "CI_"))}
    planned = {}
    for row in ("| uc-002 | new title | a2 | api | current |", "| uc-002 | new title | a2 | api, ui | current |"):
        base = git(tmp_path, "rev-parse", "HEAD")
        git(tmp_path, "checkout", "-q", "-b", f"change-{len(planned)}")
        index = tmp_path / INDEX
        index.write_text(re.sub(r"\| uc-002 .*", row, index.read_text()))
        git(tmp_path, "commit", "-q", "-am", "index")
        git(tmp_path, "checkout", "-q", "develop")
        git(tmp_path, "merge", "-q", "--no-ff", "-m", "merge", f"change-{len(planned)}")
        for event in ("pull_request", "merge_group"):
            done = subprocess.run(
                ["bash", "scripts/ci-plan.sh", base],
                cwd=tmp_path,
                env=env | {"GITHUB_EVENT_NAME": event},
                capture_output=True,
                text=True,
                check=False,
            )
            assert done.returncode == 0, done.stderr
            lines = done.stdout.splitlines()
            planned[row, event] = [x for x in lines if x.startswith(("usecases=", "usecases_own="))]
    off, on = ["usecases=false", "usecases_own=false"], ["usecases=true", "usecases_own=true"]
    assert list(planned.values()) == [off, off, on, on], planned
