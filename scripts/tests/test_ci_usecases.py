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
