"""The sample base's proof runner: what it refuses to score, how it weighs a confident wrong answer, when it calls two
runs unstable, and that every question's expected answer is in the text of the document it names."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

FOLDER = Path(__file__).resolve().parents[1] / "experiments" / "sample_base"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"sample_base_{name}", FOLDER / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


proof = load("proof")
make_base = load("make_base")


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("sample-base")
    make_base.main(["make_base.py", str(out)])
    return out


def test_a_stack_whose_models_are_scripted_records_no_score_and_says_why() -> None:
    scripted = [{"role": "answer", "alias": "default", "modelId": "fake", "baseUrl": "http://127.0.0.1:19746/v1"}]
    real = [{"role": "answer", "alias": "default", "modelId": "gpt-4.1-mini", "baseUrl": "https://api.openai.com/v1"}]
    assert "scripted" in (proof.refusal(scripted) or "")
    assert proof.refusal(real) is None


def test_a_confident_wrong_answer_scores_below_a_decline() -> None:
    declined = [proof.Row("u1", "decline", answered=False, answer_ok=False, cite_ok=False, seconds=1.0)] * 10
    wrong = [proof.Row("u1", "decline", answered=True, answer_ok=False, cite_ok=False, seconds=1.0)] * 10
    assert proof.points(declined) > proof.points(wrong)
    assert proof.points(wrong) < 0


def test_two_runs_five_points_apart_fail_and_are_reported_not_averaged() -> None:
    reason = proof.unstable(30, 25)
    assert reason and "5" in reason
    assert proof.unstable(30, 29) is None


def test_every_expected_answer_is_in_the_text_of_its_document(built: Path) -> None:
    assert proof.check(built) == []


def test_a_wrong_expected_answer_cannot_enter_the_set(built: Path) -> None:
    asked = json.loads((FOLDER / "questions.json").read_text())["questions"]
    answerable = next(q for q in asked if q["facts"])
    fact = {**answerable["facts"][0], "answer_has": [["a name no document holds"]]}
    bad = {**answerable, "facts": [fact]}
    problems = proof.check(built, [bad])
    assert problems and answerable["id"] in problems[0]
