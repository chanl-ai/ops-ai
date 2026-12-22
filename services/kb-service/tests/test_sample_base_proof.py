"""The sample base's proof runner: what it refuses to score, how it weighs a confident wrong answer, when it calls two
runs unstable, that every question's expected answer is in the text of the document it names, and how a run asks again,
leaves a question out, reports cost on staging, refuses a staging switch and cleans up after a failure."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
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


def test_a_row_piece_holds_the_row_a_pipe_form_question_quotes() -> None:
    """The question set quotes a table row as cells joined by " | "; a row piece writes each cell on its own line, so a
    literal match drops a first piece that is right, and a cell must not match inside a longer figure."""
    quoted = "reads received on time | 99.5 percent | Tomas Varga"
    resp = {"answer": "Tomas Varga, 99.5 percent [1]", "citations": [{"n": 1, "documentId": "d1"}]}

    def top(text: str) -> bool:
        asked = {"id": "q", "facts": [{"docs": ["levels.xlsx"], "piece_has": quoted, "answer_has": [["Tomas"]]}]}
        return proof._graded(asked, {**resp, "chunks": [{"text": text}]}, {"d1": "levels.xlsx"}, 1.0).top_ok

    row = "Measure: reads received on time\nTarget: 99.5 percent\nOwner: Tomas Varga"
    table = "Measure | Target\nrecover | fifteen minutes | Grace\nreads received on time | 99.5 percent | Tomas Varga"
    sibling = "Measure: Time to recover the Head-end system\nTarget: fifteen minutes\nOwner: Grace Lindqvist"
    assert top(row) is True and top(table) is True and top(sibling) is False
    assert top("Measure: reads received on time\nTarget: 199.5 percent\nOwner: Tomas Varga") is False


def test_a_table_question_quoting_cells_from_two_rows_cannot_enter_the_set(built: Path) -> None:
    """A row quoted with one row's name and another row's owner is in no row of the file, even though each cell is."""
    asked = proof.question_set("tables")
    assert proof.check(built, asked) == []
    by_doc: dict[str, list[dict[str, Any]]] = {}
    for q in asked:
        by_doc.setdefault(q["facts"][0]["docs"][0], []).append(q)
    first, second = next(qs for qs in by_doc.values() if len(qs) > 1)[:2]
    cells = [*first["facts"][0]["piece_has"].split(" | ")[:1], second["facts"][0]["piece_has"].split(" | ")[-1]]
    # The expected answer is a cell the mixed row holds, so only the one-row rule can refuse it.
    fact = {**first["facts"][0], "piece_has": " | ".join(cells), "answer_has": [[cells[-1]]]}
    problems = proof.check(built, [{**first, "facts": [fact]}])
    assert problems and first["id"] in problems[0]


def test_a_run_that_would_exceed_the_call_cap_is_refused_before_it_starts(capsys: pytest.CaptureFixture[str]) -> None:
    """24 table questions asked once cost 24 answer calls; a cap below that refuses before any sign-in or upload."""
    code = proof.main(["proof.py", "--tables", "--answers", "--max-calls", "10"])
    assert code == 2 and "--max-calls" in capsys.readouterr().out
    cap = load("table_eval").over_budget
    assert cap(24, 1, 60) is None and cap(24, 3, 60) and cap(24, 3, 72) is None


def _result(mode: str, label: str, hits: int) -> dict[str, Any]:
    return {
        "mode": mode, "label": label, "table_rows": label == "after", "table_total": 24, "calls": {},
        "passes": [{"points": None, "table_hits": hits}],
    }  # fmt: skip


def test_compare_exits_non_zero_when_the_after_run_finds_fewer_table_rows(tmp_path: Path) -> None:
    """The before and after runs are two files; one that is lower in table hits, or not the same kind of run, fails."""
    files: dict[str, str] = {}
    for name, result in {
        "before": _result("retrieval", "before", 22),
        "lower": _result("retrieval", "after", 21),
        "same": _result("retrieval", "after", 22),
        "answers": _result("answers", "after", 24),
    }.items():
        files[name] = str(tmp_path / f"{name}.json")
        Path(files[name]).write_text(json.dumps(result))
    assert proof.main(["proof.py", "--compare", files["before"], files["lower"]]) == 1
    assert proof.main(["proof.py", "--compare", files["before"], files["same"]]) == 0
    assert proof.main(["proof.py", "--compare", files["before"], files["answers"]]) == 2
    # Two runs on the same side of the switch (kb-service was not restarted between them) compare nothing.
    assert proof.main(["proof.py", "--compare", files["lower"], files["same"]]) == 2


def _compared(tmp_path: Path, before: dict[str, Any], after: dict[str, Any]) -> int:
    """`--compare` over two result files, as `make kb-proof` runs it."""
    paths: list[str] = []
    for name, result in (("before", before), ("after", after)):
        paths.append(str(tmp_path / f"{name}.json"))
        Path(paths[-1]).write_text(json.dumps(result))
    return proof.main(["proof.py", "--compare", *paths])


def test_compare_judges_a_drop_to_zero_but_not_a_zero_that_never_moved(tmp_path: Path) -> None:
    """Two runs that found no table row cannot show the after run found fewer (exit 2); a rise from zero passes and a
    fall to zero fails."""
    assert _compared(tmp_path, _result("retrieval", "before", 0), _result("retrieval", "after", 0)) == 2
    assert _compared(tmp_path, _result("retrieval", "before", 0), _result("retrieval", "after", 22)) == 0
    assert _compared(tmp_path, _result("retrieval", "before", 22), _result("retrieval", "after", 0)) == 1


def test_compare_refuses_runs_indexed_with_different_embedders(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Hits move with the embedding model for a reason other than the switch, so such runs compare nothing (exit 2). Two
    runs with no embedder still compare, and say the pass proves the keyword lane only."""

    def run(label: str, embedder: str) -> dict[str, Any]:
        return {**_result("retrieval", label, 22), "embedder": embedder}

    assert _compared(tmp_path, run("before", "text-embedding-3-small"), run("after", "none")) == 2
    assert _compared(tmp_path, run("before", "text-embedding-3-small"), run("after", "text-embedding-3-small")) == 0
    capsys.readouterr()
    assert _compared(tmp_path, run("before", "none"), run("after", "none")) == 0
    assert "keyword search only" in capsys.readouterr().out


class _TwinKb:
    """The knowledge routes a twin probe calls: a base whose source splits as `strategies`, and a search that gives
    back the asked row whole when `own_row` is set, else a passage that is no row."""

    def __init__(self, strategies: list[str], own_row: bool) -> None:
        self.strategies = strategies
        self.own_row = own_row

    def knowledge_bases_get(self, _kb: str) -> dict[str, Any]:
        return {
            "attached": [{"source": {"ingest": {"strategies": self.strategies}}}],
            "embedding": {"embedded": True, "model": "text-embedding-3-small"},
        }

    def knowledge_bases_search(self, body: dict[str, Any]) -> dict[str, Any]:
        _, fees = proof._made().wire_table()
        asked = next((n for n in fees if n in body["question"]), "")
        if not self.own_row:
            return {"passages": [{"text": "a passage that is no row"}]}
        row = f"| {asked} | cut-off 9:00 | settles in 1 days | {fees[asked]} | {proof._made().WIRE_NOTE} |"
        return {"passages": [{"text": row}]}

    def knowledge_bases_remove(self, _kb: str) -> None:
        return None


class _TwinKnowledge:
    def add_base(self, *_a: Any, **_k: Any) -> dict[str, Any]:
        return {"id": "kb_twins"}

    def add_page(self, *_a: Any, **_k: Any) -> dict[str, Any]:
        return {}


class _TwinOps:
    """The client a twin probe signs in with."""

    def __init__(self, strategies: list[str], own_row: bool) -> None:
        self.knowledge = _TwinKnowledge()
        self.raw = SimpleNamespace(kb=_TwinKb(strategies, own_row))

    def __enter__(self) -> _TwinOps:
        return self

    def __exit__(self, *_: object) -> None:
        return None


@pytest.mark.parametrize(
    ("strategies", "own_row", "code"),
    [
        (["structure", "table_rows"], False, 1),
        (["structure", "table_rows"], True, 0),
        (["structure"], False, 0),
    ],
    ids=["rows on, row missed", "rows on, every row first", "rows off, row missed"],
)
def test_the_twin_probe_fails_a_missed_row_only_on_a_stack_that_splits_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, strategies: list[str], own_row: bool, code: int
) -> None:
    """The before leg runs on a stack that splits no rows and is red by construction; only the after leg may fail the
    run, and a probe that finds every row first passes."""

    def no_wait(_ops: Any, _kb: str, _expected: int) -> dict[str, str]:
        return {}

    def signed_in() -> _TwinOps:
        return _TwinOps(strategies, own_row)

    def reader() -> dict[str, str]:
        return {}

    def counts() -> dict[str, int]:
        return {"answer": 0, "embedding": 0, "total": 0}

    monkeypatch.setattr(proof, "RESULTS", tmp_path)
    monkeypatch.setattr(proof, "_wait_indexed", no_wait)
    stack = proof.Stack({}, {"email": "maya@example.test"}, signed_in, reader, counts)
    args = SimpleNamespace(label=None, alias="default")
    assert proof._twins(args, "twins-retrieval", stack) == code


def test_the_table_subset_is_the_24_and_the_full_set_stays_the_54() -> None:
    """New table questions sit in questions.json beside the 54 but are asked only by --tables."""
    full, tables, everything = (proof.question_set(which) for which in ("full", "tables", "all"))
    old = {"q11", "q12", "q13", "q14", "q15", "q41", "q42", "q43"}
    ids, asked_in_full = {q["id"] for q in tables}, {q["id"] for q in full}
    assert (len(full), len(tables), len(everything)) == (54, 24, 70)
    assert old <= ids and old <= asked_in_full
    assert len(ids - old) == 16 and (ids - old).isdisjoint(asked_in_full)
    assert sum(1 for q in full if q.get("false_decline")) == 8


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


# The runs below go through proof.main, the command's entry point, with only the outside faked: the sign-in helper, the
# SDK client, the models service, the wait between a question and its retry, and the answer model (each question's
# reply is built from the question's own facts, or is a timeout the test scripted).


class Down(Exception):
    """The files service going away partway through a run."""


class Kept(Exception):
    """The files service refusing to delete a file."""


class Service:
    """What the fake stack was asked and what it holds: the questions by ask number, the files and the bases."""

    def __init__(self, asked: list[dict[str, Any]]) -> None:
        self.by_question = {q["question"]: q for q in asked}
        self.script: dict[str, list[str]] = {}  # a question's reply to its 1st, 2nd... ask: "ok" or why it was skipped
        self.asks: dict[str, int] = {}
        self.files: dict[str, str] = {}  # file id to file name
        self.documents: dict[str, dict[str, str]] = {}
        self.stored = 0
        self.fail_store_on: int | None = None  # the nth upload fails
        self.refuse_delete: set[str] = set()
        self.deleted: list[str] = []
        self.removed: list[str] = []
        self.bases = 0

    def reply(self, question: str) -> dict[str, Any]:
        q = self.by_question[question]
        n = self.asks[q["id"]] = self.asks.get(q["id"], 0) + 1
        said = self.script.get(q["id"], [])
        if n <= len(said) and said[n - 1] != "ok":
            return {"answerSkipped": said[n - 1], "answer": "", "chunks": [], "citations": []}
        if not q["facts"]:
            return {"noAnswer": True, "answer": proof.NO_ANSWER, "chunks": [], "citations": []}
        facts = q["facts"]
        citations = [
            {"n": i, "documentId": f"doc-{f['docs'][0]}", **({"page": f["page"]} if f.get("page") else {})}
            for i, f in enumerate(facts, 1)
        ]
        words = " ".join(group[0] for f in facts for group in f["answer_has"])
        return {
            "answer": f"{words} " + "".join(f"[{c['n']}]" for c in citations),
            "chunks": [{"text": facts[0]["piece_has"]}],
            "citations": citations,
        }


class Client:
    """The SDK client a run signs in with. It answers both ways a file reaches the service: `upload` and the ticketed
    create and complete calls."""

    def __init__(self, service: Service) -> None:
        self.service = service
        self.knowledge = self
        self.raw = SimpleNamespace(kb=self, files=self)

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def add_base(self, _name: str, owner: str = "") -> dict[str, Any]:
        self.service.bases += 1
        return {"id": f"kb-{self.service.bases}"}

    def _store(self, name: str) -> str:
        self.service.stored += 1
        if self.service.stored == self.service.fail_store_on:
            raise Down("the files service is not answering")
        file_id = f"file-{len(self.service.files) + 1}"
        self.service.files[file_id] = name
        return file_id

    def upload(self, name: str, _content: bytes, **_: Any) -> dict[str, Any]:
        return {"id": self._store(name)}

    def files_create_upload(self, meta: dict[str, Any], **_: Any) -> dict[str, Any]:
        return {"fileId": self._store(meta["name"])}

    def files_complete_upload(self, file_id: str) -> dict[str, Any]:
        return {"file": {"id": file_id}}

    def files_delete(self, file_id: str) -> None:
        if file_id in self.service.refuse_delete:
            raise Kept("409 the file is in use")
        self.service.deleted.append(file_id)

    def knowledge_bases_get(self, _kb: str) -> dict[str, Any]:
        return {
            "attached": [{"source": {"ingest": {"strategies": ["structure", "table_rows"]}}}],
            "embedding": {"embedded": True, "model": "text-embedding-3-small"},
        }

    def knowledge_bases_add_documents(self, _kb: str, body: dict[str, Any]) -> None:
        for file_id in body["fileIds"]:
            name = self.service.files[file_id]
            self.service.documents[f"doc-{name}"] = {"id": f"doc-{name}", "path": name, "status": "indexed"}

    def knowledge_bases_list_documents(self, _kb: str, **_: Any) -> dict[str, Any]:
        return {"items": list(self.service.documents.values()), "pagination": {"hasNext": False}}

    def knowledge_bases_query(self, _kb: str, body: dict[str, Any]) -> dict[str, Any]:
        return self.service.reply(body["question"])

    def knowledge_bases_remove(self, kb_id: str) -> None:
        self.service.removed.append(kb_id)


class Harness:
    def __init__(self, service: Service, sign_ins: list[tuple[str, str]], results: Path, out: Any) -> None:
        self.service = service
        self.sign_ins = sign_ins
        self.results = results
        self._out = out

    def output(self) -> str:
        return str(self._out.readouterr().out)

    def run(self, argv: list[str]) -> tuple[int, str]:
        """The exit code and what the run printed. A command line the parser turns away fails the test."""
        try:
            code = proof.main(["proof.py", *argv])
        except SystemExit as stop:
            pytest.fail(f"the run never started, SystemExit({stop.code}): {self._out.readouterr().err[-300:]}")
        return code, self.output()

    def scores(self) -> list[int]:
        """The points every saved result file records; a run that recorded no score has none."""
        saved = [json.loads(p.read_text()) for p in self.results.glob("*.json")]
        return [p["points"] for r in saved for p in r["passes"] if p["points"] is not None]


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Harness:
    service = Service(proof.question_set("full"))
    sign_ins: list[tuple[str, str]] = []

    def addresses(env: str) -> dict[str, str]:
        return {"platform": f"https://platform.{env}.test", "models": f"https://models.{env}.test"}

    def token(env: str, who: str, _urls: dict[str, str], **_: Any) -> dict[str, str]:
        sign_ins.append((env, who))
        return {"token": f"token-{who}", "email": f"{who}@example.test", "team": "team-home"}

    monkeypatch.setitem(sys.modules, "api_as", SimpleNamespace(addresses=addresses, token=token))

    def signed_in(**_: Any) -> Client:
        return Client(service)

    monkeypatch.setattr(proof, "OpsAI", signed_in)

    def models(request: httpx.Request) -> httpx.Response:
        # Staging keeps the call log internal; a local stack lists the calls and what they cost.
        path = request.url.path
        if path == "/v1/models/aliases":
            return httpx.Response(200, json={"data": {"data": [{"modelId": "gpt-5.4-mini", "providerId": "p1"}]}})
        if path == "/v1/models/providers":
            return httpx.Response(200, json={"data": {"data": [{"baseUrl": "https://api.openai.com/v1"}]}})
        if path == "/v1/models/calls" and "staging" not in request.url.host:
            return httpx.Response(200, json={"data": {"byKey": [{"cost": 0.0, "calls": 0}]}})
        return httpx.Response(403, json={"error": "internal"})

    real_client = httpx.Client

    def models_client(**kwargs: Any) -> httpx.Client:
        return real_client(transport=httpx.MockTransport(models), **kwargs)

    def no_wait(_seconds: float) -> None:
        return None

    monkeypatch.setattr(proof.httpx, "Client", models_client)
    monkeypatch.setattr(proof.time, "sleep", no_wait)
    monkeypatch.setattr(proof, "RESULTS", tmp_path / "results")
    return Harness(service, sign_ins, tmp_path / "results", capsys)


def _answerable(n: int) -> list[str]:
    return [q["id"] for q in proof.question_set("full") if q["facts"]][:n]


def test_a_timeout_or_unavailable_model_is_asked_once_more_and_a_question_still_unanswered_is_named(
    harness: Harness, built: Path
) -> None:
    lost, slow = _answerable(2)
    harness.service.script = {lost: ["timeout"] * 4, slow: ["model_unavailable: provider_timeout"]}
    code, out = harness.run([str(built)])
    # Each run asks a skipped question once more: `lost` four times over the two runs, `slow` three (its retry answers).
    assert (harness.service.asks[lost], harness.service.asks[slow]) == (4, 3), harness.service.asks
    assert re.search(rf"\b{lost}\b", out) and "left out" in out, out
    assert code == 0, (code, out)


@pytest.mark.parametrize(
    ("left_out", "code", "scored"),
    [(3, 0, True), (4, 2, False)],
    ids=["three left out are scored on", "four left out are not measurable"],
)
def test_more_than_three_questions_left_out_in_a_run_exit_2_and_record_no_score(
    harness: Harness, built: Path, left_out: int, code: int, scored: bool
) -> None:
    harness.service.script = {q: ["timeout"] * 4 for q in _answerable(left_out)}
    got, out = harness.run([str(built)])
    assert (got, bool(harness.scores())) == (code, scored), (got, out)
    assert ("NOT MEASURABLE" in out) == (code == 2), out


def test_a_question_left_out_of_one_run_is_counted_in_neither_run(harness: Harness, built: Path) -> None:
    """Three answerable questions time out in the first run only: counted there as misses they would put the runs three
    points apart, and the proof would fail on a swing between two different sets of questions."""
    harness.service.script = {q: ["timeout", "timeout"] for q in _answerable(3)}
    code, out = harness.run([str(built)])
    assert code == 0, (code, out)


def test_a_staging_run_with_no_spend_reading_exits_3_and_says_cost_was_not_measured(
    harness: Harness, built: Path
) -> None:
    code, out = harness.run([str(built), "--env", "staging", "--team", "team-roles"])
    assert code == 3, (code, out)
    assert "not measured" in out and "0.0 cents" not in out, out


@pytest.mark.parametrize(
    ("flags", "named"),
    [(["--env", "staging"], "--team"), (["--env", "staging", "--team", "team-roles", "--cold"], "--cold")],
    ids=["no team", "cold"],
)
def test_staging_without_a_team_or_with_cold_is_refused_before_any_sign_in(
    harness: Harness, built: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str], named: str
) -> None:
    monkeypatch.setenv("OPS_PORT_OFFSET", "11000")
    docker: list[Any] = []

    def no_docker(*args: Any, **_: Any) -> None:
        docker.append(args)
        raise AssertionError("a staging run emptied a local database")

    monkeypatch.setattr(proof.subprocess, "run", no_docker)
    code, out = harness.run([str(built), *flags])
    assert (code, named in out) == (2, True), (code, out)
    assert (harness.sign_ins, docker) == ([], []), "the run signed in or reached for docker before refusing"


def test_a_run_that_fails_partway_removes_its_base_and_files_and_names_a_file_the_service_keeps(
    harness: Harness, built: Path
) -> None:
    service = harness.service
    service.fail_store_on = 3  # the third upload fails; the first two files exist
    service.refuse_delete = {"file-1"}
    with pytest.raises(Down):
        harness.run([str(built)])
    out = harness.output()
    assert service.removed == ["kb-1"], service.removed
    assert service.deleted == ["file-2"], (service.deleted, out)
    assert "file-1" in out, out
