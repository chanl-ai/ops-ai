"""The Gherkin stories' SDK driver (packages/usecase-bdd/abilities/sdk_py.py), without a stack."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

DRIVER = Path(__file__).resolve().parents[2] / "packages/usecase-bdd/abilities/sdk_py.py"
spec = importlib.util.spec_from_file_location("usecase_bdd_sdk", DRIVER)
assert spec and spec.loader
sdk_py = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sdk_py)


def test_facts_after_a_decision_are_read_once_the_run_has_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    """A decided run is queued, then running, before its save step writes the correction."""
    statuses = iter(["queued", "running", "completed"])
    seen: list[str] = []

    def run(run_id: str) -> dict[str, Any]:
        seen.append(next(statuses))
        return {"status": seen[-1], "steps": []}

    def read(extraction_id: str) -> dict[str, Any]:
        return {"records": [{"values": {}}], "corrections": ["saved"] if seen[-1] == "completed" else []}

    raw = SimpleNamespace(
        agents=SimpleNamespace(runs_get_engine=run), documents=SimpleNamespace(documents_get_extraction=read)
    )
    monkeypatch.setattr(sdk_py, "person", lambda a, who: SimpleNamespace(raw=raw))
    monkeypatch.setattr(sdk_py.time, "sleep", lambda s: None)
    assert sdk_py.facts({"runId": "r", "extractionId": "e", "settle": True})["corrections"] == ["saved"]
