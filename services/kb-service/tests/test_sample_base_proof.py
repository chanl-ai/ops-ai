"""The sample base's proof runner: what it refuses to score, how it weighs a confident wrong answer, when it calls two
runs unstable, and that every question's expected answer is in the text of the document it names."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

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


def _good(n: int = 10) -> list[Any]:
    return [proof.Row(f"q{i}", "answer", answered=True, answer_ok=True, cite_ok=True, seconds=1.0) for i in range(n)]


def test_a_run_whose_answer_step_is_skipped_is_not_measurable() -> None:
    skipped = [proof.Row("q1", "answer", answered=False, answer_ok=False, cite_ok=False, seconds=1.0, skipped="budget")]
    code, line = proof.verdict(_good() + skipped, _good(), spent=1.0, documents=48)
    assert code == 2 and "NOT MEASURABLE" in line, (code, line)


def test_a_cost_above_five_cents_per_document_fails() -> None:
    code, line = proof.verdict(_good(), _good(), spent=48 * 0.06, documents=48)
    assert code == 1 and "per document" in line, (code, line)
    assert proof.verdict(_good(), _good(), spent=48 * 0.04, documents=48)[0] == 0


def test_every_expected_answer_is_in_the_text_of_its_document(built: Path) -> None:
    assert proof.check(built) == []


def test_a_wrong_expected_answer_cannot_enter_the_set(built: Path) -> None:
    asked = json.loads((FOLDER / "questions.json").read_text())["questions"]
    answerable = next(q for q in asked if q["facts"])
    fact = {**answerable["facts"][0], "answer_has": [["a name no document holds"]]}
    bad = {**answerable, "facts": [fact]}
    problems = proof.check(built, [bad])
    assert problems and answerable["id"] in problems[0]


def test_a_decline_term_any_document_holds_is_found_by_the_star_scope(built: Path) -> None:
    held: dict[str, Any] = {
        "id": "qx", "kind": "unanswerable", "project": "p", "question": "?", "facts": [],
        "absent": [{"term": "Priya Raman", "within": "*"}],
    }  # fmt: skip
    assert "answerable" in "".join(proof.check(built, [held]))


def test_a_result_that_cites_a_passage_the_answer_never_named_is_not_cited() -> None:
    asked = {"id": "q", "facts": [{"docs": ["a.pdf"], "piece_has": "x", "answer_has": [["yes"]]}]}
    resp = {
        "answer": "Yes. [2]",
        "chunks": [{"text": "x"}],
        "citations": [{"n": 1, "documentId": "d1"}, {"n": 2, "documentId": "d2"}],
    }
    row = proof._graded(asked, resp, {"d1": "a.pdf", "d2": "b.pdf"}, 1.0)
    assert row.cite_ok is False


def test_a_cited_sheet_row_that_states_the_named_fact_in_other_words_supports_it() -> None:
    fact = "The applications decided within two days target is 80 percent"
    asked = {"id": "q", "facts": [{"docs": ["notes.docx"], "piece_has": fact, "answer_has": [["80"]]}]}
    resp = {"answer": "80 percent. [1]", "chunks": [{"text": "x"}], "citations": [{"n": 1, "documentId": "d1"}]}
    sheet = "measure | target | owner\napplications decided within two days | 80 percent | Yuki"
    assert proof._graded(asked, resp, {"d1": "levels.xlsx"}, 1.0, {"levels.xlsx": sheet}).cite_ok is True
    other = "applications decided within two days | 60 percent | Yuki"
    assert proof._graded(asked, resp, {"d1": "levels.xlsx"}, 1.0, {"levels.xlsx": other}).cite_ok is False


def test_one_miss_in_any_run_fails_the_proof() -> None:
    ok = proof.Row("q", "answer", True, True, True, 1.0)
    missed = proof.Row("q", "answer", True, False, True, 1.0)
    assert proof._misses([], [ok, missed]) == 1 and proof._misses([], [ok]) == 0


@pytest.mark.parametrize(
    ("running", "expected"),
    [
        (["ops-runtime-11000-postgres-1", "ops-runtime-postgres-1"], ("ops-runtime-11000-postgres-1", "ops_runtime")),
        (["ops-runtime-postgres-1"], ("ops-runtime-postgres-1", "ops_runtime_11000")),
    ],
)
def test_cold_empties_the_scores_of_the_database_the_stack_reads(running: list[str], expected: tuple[str, str]) -> None:
    """An offset stack with its own database container reads `ops_runtime` there; clearing the shared container's
    `ops_runtime_<offset>` instead leaves the stack's cached scores, and a cold run reuses one scoring pass."""
    assert proof._score_store("11000", running) == expected
