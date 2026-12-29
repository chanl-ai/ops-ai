"""CI and the nightly leave out a registry row marked deployed-only (ci_usecases.NOT_RUN), so the use case lint allows
the word only where nothing could run without a deployed app: every script of the row refuses, before anything else
does, to start without a deployed origin."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_usecases  # pyright: ignore[reportMissingImports]
import ci_usecases  # pyright: ignore[reportMissingImports]

GUARD = "const ORIGIN = requireStagingOrigin(process.env.STG_ORIGIN);\n"
CHECK = "check('1 refused', response.status === 403);\n"


def _tree(root: Path, mark: str = "deployed-only #12", **scripts: str) -> list[str]:
    cases = root / "docs/usecases"
    (cases / "console/scripts").mkdir(parents=True)
    (cases / "README.md").write_text(
        "| Id | Service | Title | Layers | Status |\n|---|---|---|---|---|\n"
        f"| uc-900 | console | Read the deployed team | ui | current {mark} |\n"
    )
    for layer, text in scripts.items():
        (cases / f"console/scripts/test-uc-900-{layer}.mjs").write_text(text)
    (root / "scripts").mkdir()
    (root / check_usecases.BASELINE).write_text("")
    errors, _ = check_usecases.run(root, None)
    return [e.split(":")[0] for e in errors if e.startswith("deployed-only ")]


def test_a_deployed_only_row_is_not_asked_for() -> None:
    row = "| uc-900 | console | Read the deployed team | ui | current deployed-only #12 |\n"
    assert ci_usecases.runnable(row) == []


def test_a_row_whose_scripts_refuse_without_a_deployed_origin_may_be_deployed_only(tmp_path: Path) -> None:
    assert _tree(tmp_path, ui=GUARD + CHECK) == []


@pytest.mark.parametrize(
    "scripts",
    [
        {},
        {"ui": CHECK},
        {"ui": "if (process.env.STG_ORIGIN) {\n  " + GUARD + "}\n" + CHECK},
        {"ui": "const browser = await chromium.launch();\n" + GUARD + CHECK},
        {"ui": GUARD + CHECK, "sdk": CHECK},
        {"ui": GUARD.replace("STG_ORIGIN)", "STG_ORIGIN ?? 'http://localhost:3016')") + CHECK},
    ],
    ids=[
        "no script",
        "no refusal",
        "refusal only on one branch",
        "refusal after the browser started",
        "one of two layers",
        "an address to fall back on",
    ],
)
def test_a_row_that_could_run_without_one_may_not_be_deployed_only(tmp_path: Path, scripts: dict[str, str]) -> None:
    assert _tree(tmp_path, **scripts) == ["deployed-only uc-900"]


def test_a_mark_that_names_no_issue_is_refused(tmp_path: Path) -> None:
    assert _tree(tmp_path, mark="deployed-only", ui=GUARD + CHECK) == ["deployed-only uc-900"]
