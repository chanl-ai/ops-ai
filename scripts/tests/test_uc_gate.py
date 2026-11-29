"""uc_gate and its commands: a low-memory machine starts nothing, and a batch stops and names what is left."""

import importlib.util
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import uc_gate  # noqa: E402


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_start_refuses_under_min_free_and_names_the_numbers(monkeypatch):
    monkeypatch.setenv("UC_FREE_PERCENT", "20")
    monkeypatch.delenv("UC_GATE", raising=False)
    assert "20%" in uc_gate.start_refusal() and "25%" in uc_gate.start_refusal()
    monkeypatch.setenv("MIN_FREE", "10")
    assert uc_gate.start_refusal() is None


def test_stop_names_the_ids_left_and_off_skips_the_gate(monkeypatch):
    monkeypatch.setenv("UC_FREE_PERCENT", "9")
    monkeypatch.delenv("UC_GATE", raising=False)
    assert uc_gate.stop_refusal(["uc-2", "uc-3"]).endswith("left: uc-2 uc-3")
    monkeypatch.setenv("UC_GATE", "off")
    assert uc_gate.stop_refusal(["uc-2"]) is None


def test_batch_stops_before_the_first_use_case_and_runs_none(monkeypatch, capsys):
    monkeypatch.setenv("UC_FREE_PERCENT", "20")
    monkeypatch.setenv("MIN_FREE", "5")  # may start, but the 15 percent stop line is already crossed
    monkeypatch.setenv("STOP_FREE", "99")
    monkeypatch.delenv("UC_GATE", raising=False)
    batch = load("usecase_batch")
    monkeypatch.setattr(sys, "argv", ["usecase_batch.py", "uc-1", "uc-2:api"])
    monkeypatch.setattr(batch, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran a use case")))
    assert batch.main() == 1
    out = capsys.readouterr().out
    assert "left: uc-1 uc-2:api" in out and out.count("SKIPPED") == 2


def test_history_lists_latest_and_green_newest_first(tmp_path, monkeypatch):
    runs = (("1/ui.json", "2026-11-02T00:00:00Z", 1), ("1/ui.green.json", "2026-11-01T00:00:00Z", 0))
    for name, at, exit_code in runs:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        failed = ["3 the page shows the key"] if exit_code else []
        record = {"layer": "ui", "at": at, "exit": exit_code, "commit": "abc1234567", "checks": {"failed": failed}}
        path.write_text(json.dumps(record))
    monkeypatch.setenv("OPS_EVIDENCE_DIR", str(tmp_path))
    lines = load("uc_history").records("uc-1")
    text = [load("uc_history").line(r) for r in lines]
    assert text[0].endswith("FAIL (latest) 3 the page shows the key") and "PASS (green)" in text[1]


def test_vs_develop_words(monkeypatch):
    mod = load("uc_vs_develop")
    assert mod.verdict(1, 1) == "also red on develop" and mod.verdict(1, 0) == "new on this branch"
