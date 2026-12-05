"""The picker keeps the use cases a pull request adds or changes when the affected set is wider than one run fits."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ci_usecases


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
    assert "skipped" in why and "uc-9" in why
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

    held, _ = ci_usecases.without_own({"uc-957"}, ci_usecases.own_layers(paths, ["uc-957"], tmp_path), layers)

    assert held == {"uc-957:sdk"}
