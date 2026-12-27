"""docs/usecases/lib/usecase_harness.py: a check the harness makes for itself (the clean-up of what the run made, the
sweep of what earlier runs left) is printed as HOUSE and is never one of the script's checks. A script whose own checks
never ran must not pass because the harness cleaned up after it."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docs" / "usecases" / "lib"))

import usecase_harness as harness


class _Gone:
    def __init__(self, status: int) -> None:
        self.status_code = status


class _Client:
    """What a script hands Scratch.track: a base URL and a delete()."""

    def __init__(self, status: int) -> None:
        self.base_url = "http://deployed.example/api/"
        self._status = status

    def delete(self, path: str, headers: dict[str, str] | None = None) -> _Gone:
        return _Gone(self._status)


def _clean_up_after_one_item(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, delete_status: int) -> None:
    monkeypatch.setenv("OPS_EVIDENCE_DIR", str(tmp_path))
    monkeypatch.setitem(harness._tally, "checked", 0)
    monkeypatch.setitem(harness._tally, "failed", 0)
    scratch = harness.Scratch()
    scratch.track(_Client(delete_status), "/api/things/1")
    scratch.cleanup()


def test_the_clean_up_check_is_printed_as_house_and_a_script_with_no_checks_of_its_own_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _clean_up_after_one_item(monkeypatch, tmp_path, 204)
    printed = capsys.readouterr().out
    assert "HOUSE everything the run made is deleted" in printed, printed
    assert "PASS" not in printed
    with pytest.raises(SystemExit) as stopped:
        harness.finish()
    assert stopped.value.code == 1
    assert "FAIL no checks ran" in capsys.readouterr().out


def test_a_clean_up_that_left_something_behind_still_fails_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _clean_up_after_one_item(monkeypatch, tmp_path, 500)
    harness.check("a check of the script", True)
    assert "FAIL everything the run made is deleted" in capsys.readouterr().out
    with pytest.raises(SystemExit) as stopped:
        harness.finish()
    assert stopped.value.code == 1
