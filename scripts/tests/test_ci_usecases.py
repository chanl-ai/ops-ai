"""The picker keeps the use cases a pull request adds or changes when the affected set is wider than one run fits."""

import datetime as dt
import sys
import time
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ci_usecases
import quarantine


def test_over_the_cap_the_diffs_own_use_cases_still_run(tmp_path: Path) -> None:
    page = tmp_path / "docs/usecases/knowledge/new-page.md"
    page.parent.mkdir(parents=True)
    page.write_text("| Use case | |\n|---|---|\n| Id | `uc-950` |\n", encoding="utf-8")
    known = [f"uc-{n}" for n in range(900, 960)]  # 60 runnable use cases, more than the cap of 40
    paths = [
        "docs/usecases/knowledge/new-page.md",
        "docs/usecases/kb-service/scripts/test-uc-951-api.py",
        "services/kb-service/x.py",
    ]

    own = ci_usecases.own_cases(paths, known, tmp_path)
    chosen, why = ci_usecases.cap(known, own)

    assert own == ["uc-950", "uc-951"]
    assert len(chosen) == ci_usecases.MAX_PICK
    assert {"uc-950", "uc-951"} <= set(chosen)
    assert "20 left to the nightly" in why and "uc-9" in why
    assert ci_usecases.cap(known, own)[0] == chosen  # the same sample every run


def test_a_diff_touching_only_the_ui_script_still_holds_the_api_layer(monkeypatch, tmp_path: Path) -> None:
    """A pull request that changes only uc-676's ui script runs its ui layer ungated by develop's quarantine, while
    the api layer it never touched stays held."""
    ran: list[str] = []

    def fake_run(item: str, timeout: int) -> tuple[str, int, float, float, Path]:
        ran.append(item)
        # The api script fails as it does in CI, where nothing it calls is running; uc-676:ui fails in the second run.
        failing = {"uc-676", "uc-676:api"} | ({"uc-676:ui"} if ui_red else set())
        return item, 1 if item in failing else 0, 0.0, 0.0, tmp_path / "log"

    monkeypatch.setattr(ci_usecases.usecase_batch, "run", fake_run)
    monkeypatch.setattr(ci_usecases.usecase_batch, "LOGS", tmp_path / "batch")
    monkeypatch.setattr(
        ci_usecases, "git_changed", lambda base, head: ["docs/usecases/kb-service/scripts/test-uc-676-ui.mjs"]
    )
    monkeypatch.setattr(
        ci_usecases, "quarantine_data", lambda ref: {"entries": [{"id": "uc-676", "expires": "2999-01-01"}]}
    )

    ui_red = False
    assert ci_usecases.main(["run", "--base", "b", "uc-676"]) == 0
    assert "uc-676:ui" in ran

    ui_red = True
    assert ci_usecases.main(["run", "--base", "b", "uc-676"]) == 1


def test_a_layer_script_another_layer_loads_lifts_the_loading_layers(tmp_path: Path) -> None:
    """uc-957's ui and cli scripts load its api script, so a diff to the api script alone gates all three layers."""
    scripts = tmp_path / "docs/usecases/kb-service/scripts"
    scripts.mkdir(parents=True)
    (scripts / "test-uc-957-api.py").write_text("def deck() -> bytes:\n    return b''\n", encoding="utf-8")
    (scripts / "test-uc-957-ui.mjs").write_text(
        "const deck = execFileSync('uv', ['run', 'python', '-c', code, join(here, 'test-uc-957-api.py')]);\n",
        encoding="utf-8",
    )
    (scripts / "test-uc-957-cli.py").write_text(
        '_api = importlib.util.spec_from_file_location("uc957_api", Path(__file__).with_name("test-uc-957-api.py"))\n',
        encoding="utf-8",
    )
    (scripts / "test-uc-957-sdk.py").write_text("print('own steps only')\n", encoding="utf-8")
    paths = ["docs/usecases/kb-service/scripts/test-uc-957-api.py"]
    layers = {"uc-957": ["api", "sdk", "cli", "ui"]}

    held = ci_usecases.without_own({"uc-957"}, ci_usecases.own_layers(paths, ["uc-957"], tmp_path), layers)

    assert held == {"uc-957:sdk"}


def _registry(*rows: str) -> str:
    return "| Id | Service | Title | Layers | Status |\n|---|---|---|---|---|\n" + "\n".join(rows) + "\n"


def _entry(uc: str, expires: str = "2999-01-01") -> dict[str, str]:
    return {"id": uc, "owner": "a", "expires": expires}


def test_a_ui_entry_hides_neither_a_failing_api_layer_nor_a_bare_run_of_it(monkeypatch, tmp_path: Path) -> None:
    """uc-950's ui layer is parked. Run bare, a red api layer was covered by that entry; run one layer at a time, the
    entry covers the ui run and the api run gates."""
    held = {"uc-950:ui"}
    status = lambda item: ci_usecases.classify([{"id": item, "code": 1}], held)[0]["status"]  # noqa: E731
    assert (status("uc-950"), status("uc-950:api"), status("uc-950:ui")) == ("failed", "failed", "quarantined")

    (tmp_path / "README.md").write_text(
        _registry("| uc-950 | kb-service | One | api, ui | passing |"), encoding="utf-8"
    )
    monkeypatch.setattr(ci_usecases, "REGISTRY", tmp_path / "README.md")
    monkeypatch.setattr(ci_usecases, "quarantine_data", lambda ref: {"entries": [_entry("uc-950:ui")]})
    red = {"uc-950:ui"}
    ran: list[str] = []

    def fake_run(item: str, timeout: int) -> tuple[str, int, float, float, Path]:
        ran.append(item)
        return item, int(item in red), 0.0, 0.0, tmp_path / "log"

    monkeypatch.setattr(ci_usecases.usecase_batch, "run", fake_run)
    monkeypatch.setattr(ci_usecases.usecase_batch, "LOGS", tmp_path / "batch")
    assert ci_usecases.main(["run", "--slots", "1", "uc-950"]) == 0
    assert sorted(ran) == ["uc-950:api", "uc-950:ui"]
    red.add("uc-950:api")
    assert ci_usecases.main(["run", "--slots", "1", "uc-950"]) == 1


def _diff_of_lists_and_rows(monkeypatch, tmp_path: Path, was: dict, now: dict, *, was_rows: str, now_rows: str) -> None:
    """A pull request that changes only the quarantine list and the registry: the base holds `was`, the branch `now`."""
    lists = {"base": was, "HEAD": now}
    rows = {"base": was_rows, "HEAD": now_rows}
    (tmp_path / "README.md").write_text(now_rows, encoding="utf-8")
    monkeypatch.setattr(ci_usecases, "REGISTRY", tmp_path / "README.md")
    monkeypatch.setattr(ci_usecases, "git_changed", lambda base, head: ["config/quarantine.json"])
    monkeypatch.setattr(ci_usecases, "quarantine_data", lambda ref: lists.get(ref, was))
    monkeypatch.setattr(ci_usecases.affected_usecases, "registry_text", lambda ref: rows[ref])


def test_taking_a_use_case_off_the_quarantine_list_runs_it_without_the_hold(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    """Removing uc-950's entry picks it, and the base's list that still holds it does not hide a red result."""
    row = "| uc-950 | kb-service | One | api, ui | passing |"
    _diff_of_lists_and_rows(
        monkeypatch,
        tmp_path,
        {"entries": [_entry("uc-950")]},
        {"entries": []},
        was_rows=_registry(row),
        now_rows=_registry(row),
    )

    assert ci_usecases.main(["pick", "--base", "base", "--head", "HEAD"]) == 0
    assert capsys.readouterr().out.split() == ["uc-950"]

    ran: list[str] = []

    def fake_run(item: str, timeout: int) -> tuple[str, int, float, float, Path]:
        ran.append(item)
        return item, 1, 0.0, 0.0, tmp_path / "log"  # still red, as a parked use case is

    monkeypatch.setattr(ci_usecases.usecase_batch, "run", fake_run)
    monkeypatch.setattr(ci_usecases.usecase_batch, "LOGS", tmp_path / "batch")
    assert ci_usecases.main(["run", "--quarantine-ref", "base", "--base", "base", "uc-950"]) == 1
    assert ran == ["uc-950"]


def test_a_pull_request_that_parks_a_use_case_does_not_run_it(monkeypatch, tmp_path: Path, capsys) -> None:
    """Adding an entry and marking uc-951's row failing park it, and moving the expiry of uc-953's entry keeps it
    parked: nothing is picked."""
    steady = "| uc-953 | kb-service | Three | api | passing |"
    _diff_of_lists_and_rows(
        monkeypatch,
        tmp_path,
        {"entries": [_entry("uc-953", "2998-01-01")]},
        {"entries": [_entry("uc-951"), _entry("uc-953")]},
        was_rows=_registry("| uc-951 | kb-service | Two | api | passing |", steady),
        now_rows=_registry("| uc-951 | kb-service | Two | api | failing |", steady),
    )

    assert ci_usecases.main(["pick", "--base", "base", "--head", "HEAD"]) == 0
    assert capsys.readouterr().out.split() == []


def test_a_changed_registry_row_that_nothing_parks_runs_the_use_case(monkeypatch, tmp_path: Path, capsys) -> None:
    """uc-950's row drops two layers it never built; no entry holds it, so its remaining layers run."""
    was = "| uc-950 | kb-service | One | api, sdk, cli, ui | passing |"
    now = "| uc-950 | kb-service | One | api, ui | passing |"
    _diff_of_lists_and_rows(
        monkeypatch, tmp_path, {"entries": []}, {"entries": []}, was_rows=_registry(was), now_rows=_registry(now)
    )

    assert ci_usecases.main(["pick", "--base", "base", "--head", "HEAD"]) == 0
    assert capsys.readouterr().out.split() == ["uc-950"]


def test_widening_a_layer_entry_to_the_whole_use_case_runs_nothing(monkeypatch, tmp_path: Path, capsys) -> None:
    """uc-960:ui becoming a bare uc-960 parks more, not less: the ui layer must not run ungated."""
    row = "| uc-960 | kb-service | Four | api, ui | passing |"
    _diff_of_lists_and_rows(
        monkeypatch,
        tmp_path,
        {"entries": [_entry("uc-960:ui")]},
        {"entries": [_entry("uc-960")]},
        was_rows=_registry(row),
        now_rows=_registry(row),
    )

    assert ci_usecases.main(["pick", "--base", "base", "--head", "HEAD"]) == 0
    assert capsys.readouterr().out.split() == []


def test_a_base_that_has_no_registry_says_nothing_about_its_rows(monkeypatch, tmp_path: Path, capsys) -> None:
    """When the base cannot supply the registry every row would read as changed and every use case would run."""
    rows = _registry(*(f"| uc-{n} | kb-service | N | api | passing |" for n in range(900, 905)))
    _diff_of_lists_and_rows(monkeypatch, tmp_path, {"entries": []}, {"entries": []}, was_rows="", now_rows=rows)

    assert ci_usecases.main(["pick", "--base", "base", "--head", "HEAD"]) == 0
    assert capsys.readouterr().out.split() == []


def test_a_registry_sweep_runs_no_more_than_one_run_fits(monkeypatch, tmp_path: Path, capsys) -> None:
    """Fifty rows changed by one pull request: the pick stays within the cap and names what the nightly takes."""
    rows = [f"| uc-{n} | kb-service | N | api | {{status}} |" for n in range(900, 950)]
    _diff_of_lists_and_rows(
        monkeypatch,
        tmp_path,
        {"entries": []},
        {"entries": []},
        was_rows=_registry(*(r.format(status="passing") for r in rows)),
        now_rows=_registry(*(r.format(status="current") for r in rows)),
    )

    assert ci_usecases.main(["pick", "--base", "base", "--head", "HEAD"]) == 0
    chosen = capsys.readouterr().out.split()
    assert 0 < len(chosen) <= ci_usecases.MAX_PICK


def _touched_run(monkeypatch, tmp_path: Path, entries: list[dict]) -> list[str]:
    """A pull request that edits uc-486's and uc-957's ui scripts, both red, against a list holding `entries`."""
    ran: list[str] = []

    def fake_run(item: str, timeout: int) -> tuple[str, int, float, float, Path]:
        ran.append(item)
        return item, 1, 0.0, 0.0, tmp_path / "log"

    monkeypatch.setattr(ci_usecases.usecase_batch, "run", fake_run)
    monkeypatch.setattr(ci_usecases.usecase_batch, "LOGS", tmp_path / "batch")
    monkeypatch.setattr(
        ci_usecases,
        "git_changed",
        lambda base, head: [
            "docs/usecases/console/scripts/test-uc-486-ui.mjs",
            "docs/usecases/kb-service/scripts/test-uc-957-ui.mjs",
        ],
    )
    monkeypatch.setattr(ci_usecases, "quarantine_data", lambda ref: {"entries": entries})
    return ran


def test_a_touched_use_case_kept_when_touched_stays_quarantined_and_one_without_is_lifted(
    monkeypatch, tmp_path: Path
) -> None:
    kept = {"id": "uc-486", "owner": "a", "expires": "2999-01-01", "keep_when_touched": True, "card": "Layout"}
    _touched_run(monkeypatch, tmp_path, [kept])
    assert ci_usecases.main(["run", "--base", "b", "uc-486"]) == 0
    _touched_run(monkeypatch, tmp_path, [kept, _entry("uc-957")])
    assert ci_usecases.main(["run", "--base", "b", "uc-957"]) == 1


def test_an_expired_keep_or_a_false_string_is_lifted_when_touched(monkeypatch, tmp_path: Path) -> None:
    for flagged in (
        {"id": "uc-486", "owner": "a", "expires": "2000-01-01", "keep_when_touched": True, "card": "Layout"},
        {"id": "uc-486", "owner": "a", "expires": "2999-01-01", "keep_when_touched": "false", "card": "Layout"},
    ):
        _touched_run(monkeypatch, tmp_path, [flagged])
        assert ci_usecases.main(["run", "--base", "b", "uc-486"]) == 1, flagged


def test_a_keep_with_no_card_is_refused_and_a_false_string_needs_none() -> None:
    today = quarantine.dt.date(2026, 12, 21)
    entry = {"id": "uc-486", "owner": "a", "added": "2026-12-20", "expires": "2026-12-24", "issue": 700}
    refused = quarantine.problems({"entries": [{**entry, "keep_when_touched": True}]}, today)
    assert refused == ["uc-486: keep_when_touched needs the card (its title) that fixes the test"]
    assert quarantine.problems({"entries": [{**entry, "keep_when_touched": "false"}]}, today) == []


def _story_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: list[str], **features: str) -> None:
    """A checkout holding the named feature files, whose diff is `changed`."""
    folder = tmp_path / "packages/usecase-bdd/features/agents"
    folder.mkdir(parents=True)
    for name, tags in features.items():
        (folder / f"{name}.feature").write_text(f"{tags}\nFeature: {name}\n  Scenario: a\n")
    monkeypatch.setattr(ci_usecases, "ROOT", tmp_path)
    monkeypatch.setattr(ci_usecases, "git_changed", lambda base, head: changed)
    monkeypatch.setattr(ci_usecases, "reopened_between", lambda base, head, known: ({}, []))


FEATURES = "packages/usecase-bdd/features/agents"


def test_a_story_the_diff_adds_is_picked_as_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _story_tree(tmp_path, monkeypatch, [f"{FEATURES}/new.feature"], new="@uc-1013", other="@uc-1014")
    assert ci_usecases.main(["pick", "--base", "b"]) == 0
    out = capsys.readouterr()
    assert out.out.split() == ["story-uc-1013"] and "1 of them the diff's own" in out.err, out


@pytest.mark.parametrize("changed", ["steps/agents.steps.ts", "abilities/versions.ts"])
def test_a_changed_step_or_ability_picks_the_stories_that_could_use_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], changed: str
) -> None:
    _story_tree(tmp_path, monkeypatch, [f"packages/usecase-bdd/{changed}"], one="@uc-224 @model", two="@sanity")
    assert ci_usecases.main(["pick", "--base", "b"]) == 0
    assert sorted(capsys.readouterr().out.split()) == ["story-sanity", "story-uc-224"]


def test_a_story_no_job_can_name_is_red_not_counted_as_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _story_tree(tmp_path, monkeypatch, [f"{FEATURES}/loose.feature"], loose="@model")
    assert ci_usecases.main(["pick", "--base", "b"]) == 1
    assert "loose.feature" in capsys.readouterr().err
    assert ci_usecases.main(["stories"]) == 1


def test_a_picked_story_runs_on_the_jobs_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr(ci_usecases.usecase_batch, "LOGS", tmp_path)
    real = ci_usecases.usecase_batch.subprocess.Popen

    def popen(cmd: list[str], **kwargs: Any) -> Any:
        ran.append(cmd)
        return real(["true"], **kwargs)

    monkeypatch.setattr(ci_usecases.usecase_batch.subprocess, "Popen", popen)
    assert ci_usecases.needs_stack(["story-uc-1013"], tmp_path)
    assert ci_usecases.usecase_batch.run("story-uc-1013", 60)[1] == 0
    assert ran == [["make", "-s", "uc", "UC=@uc-1013", "TARGET=local", "LAYER=all"]], ran
    # `make uc` takes no slot, so its time limit counts from the start.
    monkeypatch.setattr(ci_usecases.usecase_batch.subprocess, "Popen", lambda cmd, **kw: real(["sleep", "5"], **kw))
    assert ci_usecases.usecase_batch.run("story-uc-1013", 0.2)[1] == 124


def test_stories_run_one_at_a_time_and_the_nightly_runs_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A story run writes fixed paths (result.json, the generated specs), so two at once overwrite each other."""
    _story_tree(tmp_path, monkeypatch, [], one="@uc-224 @model", two="@sanity")
    assert ci_usecases.main(["all"]) == 0
    assert {"story-uc-224", "story-sanity"} <= set(capsys.readouterr().out.split())
    running: list[str] = []
    overlapped: list[str] = []

    def fake(item: str, timeout: int) -> tuple[str, int, float, float, Path]:
        overlapped.extend(running)
        running.append(item)
        time.sleep(0.1)
        running.remove(item)
        return item, 0, 0.0, 0.0, tmp_path / "x.log"

    monkeypatch.setattr(ci_usecases.usecase_batch, "run", fake)
    monkeypatch.setattr(ci_usecases.usecase_batch, "LOGS", tmp_path / "batch")
    ci_usecases.run_ids(["story-sanity", "story-uc-224"], 3, 60, held=set())
    assert not overlapped


def test_a_flaky_story_can_be_parked_and_a_change_to_it_gates_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = {**_entry("story-uc-224", str(dt.date.today() + dt.timedelta(days=1))), "issue": 1}
    assert quarantine.problems({"entries": [entry]}, dt.date.today()) == []
    _story_tree(tmp_path, monkeypatch, [], one="@uc-224 @model")
    monkeypatch.setattr(ci_usecases, "quarantine_data", lambda ref: {"entries": [entry]})
    monkeypatch.setattr(ci_usecases.usecase_batch, "run", lambda item, timeout: (item, 1, 0.0, 0.0, tmp_path / "x.log"))
    monkeypatch.setattr(ci_usecases.usecase_batch, "LOGS", tmp_path / "batch")
    assert ci_usecases.main(["run", "story-uc-224"]) == 0
    monkeypatch.setattr(ci_usecases, "git_changed", lambda base, head: [f"{FEATURES}/one.feature"])
    assert ci_usecases.main(["run", "--base", "b", "story-uc-224"]) == 1
    # A change to a shared step is not a change to this story.
    monkeypatch.setattr(ci_usecases, "git_changed", lambda base, head: ["packages/usecase-bdd/steps/x.ts"])
    assert ci_usecases.main(["run", "--base", "b", "story-uc-224"]) == 0


REOPENED = ci_usecases.reopened_between

MIXED = "\n".join(
    [
        "@model",
        "Feature: mixed",
        "  @uc-7001",
        "  Scenario: tagged",
        "  @sanity",
        "  Scenario: quick",
        "  Scenario Outline: rows",
        "    @uc-7002",
        "    Examples: tagged rows",
        "    Examples: untagged rows",
    ]
)


def test_each_scenario_and_examples_block_needs_its_own_way_to_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Playwright picks per scenario, so a file's tags say nothing about the scenario beside the tagged one."""
    _story_tree(tmp_path, monkeypatch, [f"{FEATURES}/mixed.feature"])
    (tmp_path / FEATURES / "mixed.feature").write_text(MIXED)
    assert ci_usecases.story_files(tmp_path)[f"{FEATURES}/mixed.feature"] == [
        "story-sanity",
        "story-uc-7001",
        "story-uc-7002",
    ]
    assert ci_usecases.main(["stories"]) == 1
    assert "mixed.feature:10 " in capsys.readouterr().err


def test_a_story_taken_off_the_skip_list_is_run_to_show_it_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = {**_entry("story-uc-224", str(dt.date.today() + dt.timedelta(days=1))), "issue": 1}
    _story_tree(tmp_path, monkeypatch, [], one="@uc-224 @model")
    monkeypatch.setattr(ci_usecases, "quarantine_data", lambda ref: {"entries": [entry] if ref == "b" else []})
    monkeypatch.setattr(ci_usecases.affected_usecases, "registry_text", lambda ref: "")
    monkeypatch.setattr(ci_usecases, "reopened_between", REOPENED)
    assert ci_usecases.reopened_between("b", "HEAD", [])[0] == {"story-uc-224": {"api", "sdk", "ui"}}


def test_the_registry_is_read_from_the_scripts_checkout_wherever_it_is_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read from the caller's folder it came back empty without a word, so a replay counted too few cases."""
    monkeypatch.chdir(tmp_path)
    assert ci_usecases.affected_usecases.registry_text("HEAD")


def test_a_red_says_which_check_failed_first_and_nothing_else_of_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The night's issue is public: a check's detail can hold a reply, an address or a token, so only its name shows."""
    header = "\n== {} api: Who may see it (docs/usecases/x/scripts/test.py)\n"
    logs = {
        "uc-1": header.format("uc-1")
        + "PASS 1 signs in\nFAIL 2 the page opens: {'seen': 'Marcus Bell owes 40'}\nFAIL 3 later: x\n",
        "uc-2": header.format("uc-2") + "Traceback (most recent call last):\nhttpx.ConnectError: to db.internal\n"
        "\nuc-2 api, step by step\n  FAILED  script exited 1\n",
        "uc-3": header.format("uc-3")
        + "FAIL  mail to a.person@example.com with made-up-token-0123456789 at http://10.0.0.7/x  [Marcus Bell]\n",
        "uc-4": header.format("uc-4") + f"FAIL 1 {'long `name` @someone ' * 30}\n",
        "uc-5": "killed before its first line\n",
    }

    def fake(item: str, timeout: int) -> tuple[str, int, float, float, Path]:
        log = tmp_path / f"{item}.log"
        log.write_text(logs[item])
        return item, 1, 0.0, 0.0, log

    monkeypatch.setattr(ci_usecases.usecase_batch, "run", fake)
    monkeypatch.setattr(ci_usecases.usecase_batch, "LOGS", tmp_path)
    results = ci_usecases.run_ids(list(logs), 1, 60, held=set())
    for text in (capsys.readouterr().out, ci_usecases.report_md(results, 1, 1)):
        assert "`api, line 4: 2 the page opens`" in text
        assert "`api, line 7: script exited 1`" in text
        for private in ("Marcus", "a.person", "made-up-token", "10.0.0.7", "db.internal", "3 later"):
            assert private not in text
        assert "`no failed check in its log`" in text
        said = [line for line in text.splitlines() if line.startswith("  `")]
        assert len(said) == 5 and max(map(len, said)) < 160
        assert all(line.count("`") == 2 for line in said), said  # a code span mentions nobody


def _why(tmp_path: Path, name: str) -> str:
    log = tmp_path / "case.log"
    log.write_text(f"== uc-1 api: A (x.py)\nFAIL {name}: detail\n")
    return ci_usecases.why(log, 1)


def test_a_check_name_hides_codes_without_a_digit_paths_and_bare_addresses(tmp_path: Path) -> None:
    letters = "madeup" * 4
    for private in (
        "-".join(["sk", letters]),
        "_".join(["ghp", letters.title()]),
        "AKIA" + letters.upper()[:16],
        "/".join(["", "Users", "somebody", "Projects", "app", "roles.json"]),
        ".".join(["10", "0", "0", "7"]),
    ):
        assert _why(tmp_path, f"2 the call with {private} was refused") == (
            "api, line 2: 2 the call with [hidden] was refused"
        )
    plain = "3 a conversation keeps its configuration, notifications and read-only page"
    assert _why(tmp_path, plain) == f"api, line 2: {plain}"


def test_a_very_long_check_name_is_read_at_once(tmp_path: Path) -> None:
    started = time.monotonic()
    said = _why(tmp_path, "x" * 40_000)
    assert time.monotonic() - started < 1 and len(said) < 160


def test_a_log_that_cannot_be_read_says_so_and_the_other_cases_still_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "uc-1.log").mkdir()
    (tmp_path / "uc-2.log").write_text("FAIL 1 the page opens: x\n")
    monkeypatch.setattr(
        ci_usecases.usecase_batch, "run", lambda item, timeout: (item, 1, 0.0, 0.0, tmp_path / f"{item}.log")
    )
    monkeypatch.setattr(ci_usecases.usecase_batch, "LOGS", tmp_path)
    results = ci_usecases.run_ids(["uc-1", "uc-2"], 1, 60, held=set())
    assert {r["id"]: r["why"] for r in results} == {"uc-1": "log could not be read", "uc-2": "line 1: 1 the page opens"}
