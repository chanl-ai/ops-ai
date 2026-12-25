"""The sample base's proof runner: what it refuses to score, how it weighs a confident wrong answer, when it calls two
runs unstable, and that every question's expected answer is in the text of the document it names."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
import pytest
from ops_ai import OpsAI, OpsError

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
    stack = proof.Stack({}, {"email": "maya@example.test"}, signed_in, reader, counts, lambda: None, proof.Calls(60))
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


class _Session:
    def __enter__(self) -> _Session:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def _row(qid: str, skipped: str = "", ok: bool = True) -> Any:
    return proof.Row(qid, "answer", answered=ok, answer_ok=ok, cite_ok=ok, seconds=1.0, skipped=skipped)


@pytest.mark.parametrize(("first", "asks"), [("timeout", 2), ("model_unavailable: 503", 2), ("budget", 1)])
def test_a_timeout_or_unavailable_model_is_asked_once_more_and_nothing_else_is(
    monkeypatch: pytest.MonkeyPatch, first: str, asks: int
) -> None:
    """A timeout or an unavailable model can pass on a second ask; a spent budget cannot, so it is not asked again."""
    replies = [_row("q1", skipped=first), _row("q1")]
    calls: list[str] = []

    def asked(_ops: Any, _kb: str, q: dict[str, Any], _names: Any, _held: Any) -> Any:
        calls.append(q["id"])
        return replies[len(calls) - 1]

    monkeypatch.setattr(proof, "_asked", asked)
    monkeypatch.setattr(proof, "RETRY_WAIT_S", 0)
    rows = proof._ask_all(_Session, "kb1", [{"id": "q1"}], {}, {}, calls=proof.Calls(60))
    assert len(calls) == asks
    assert rows == [replies[asks - 1]]


def test_more_than_three_questions_left_out_in_a_run_is_not_measurable_and_three_are_scored() -> None:
    four = [_row(f"q{i}", skipped="timeout") for i in range(4)] + _good(10)[4:]
    three = [_row(f"q{i}", skipped="timeout") for i in range(3)] + _good(10)[3:]
    code, line = proof.verdict(four, _good(), spent=1.0, documents=48)
    assert code == 2 and "4 questions got no answer" in line, (code, line)
    assert proof.verdict(three, _good(), spent=1.0, documents=48)[0] == 0


def test_a_question_left_out_of_one_run_counts_in_neither() -> None:
    """q0 timed out in the first run and was missed in the second: the swing and the misses compare only the
    questions both runs measured, so the second run's miss on q0 does not fail the proof."""
    first = [_row("q0", skipped="timeout"), *_good(10)[1:]]
    second = [_row("q0", ok=False), *_good(10)[1:]]
    code, line = proof.verdict(first, second, spent=1.0, documents=48)
    assert code == 0, (code, line)


def test_a_run_with_no_spend_reading_exits_3_and_never_counts_as_a_pass_or_zero_cost() -> None:
    code, line = proof.verdict(_good(), _good(), spent=None, documents=48)
    assert code == 3 and "cost not measured" in line, (code, line)


@pytest.mark.parametrize(("team", "cold"), [(None, False), ("t_ops", True)])
def test_staging_without_a_team_or_with_cold_is_refused_before_any_sign_in(
    monkeypatch: pytest.MonkeyPatch, team: str | None, cold: bool
) -> None:
    def no_sign_in(name: str) -> Any:
        raise AssertionError(f"signed in through {name} before refusing")

    monkeypatch.setattr(proof.importlib, "import_module", no_sign_in)
    a = SimpleNamespace(env="staging", team=team, cold=cold, who="james", inspect_as="james")
    with pytest.raises(proof.table_eval.Refused):
        proof._stack(a, proof.Calls(60))


@pytest.mark.parametrize(
    ("argv", "reads_as"),
    [
        (["--env", "staging", "--team", "t_ops"], "admin"),
        ([], "security"),
        (["--env", "staging", "--team", "t_ops", "--inspect-as", "team-admin"], "team-admin"),
    ],
)
def test_the_model_reader_defaults_to_an_account_the_stack_has(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], reads_as: str
) -> None:
    signed: list[str] = []

    def addresses(env: str) -> dict[str, str]:
        return {"platform": "p", "models": "m"}

    def token(env: str, role: str, urls: dict[str, str]) -> dict[str, str]:
        signed.append(role)
        return {"token": "t", "team": "t_home"}

    def load(name: str) -> SimpleNamespace:
        return SimpleNamespace(addresses=addresses, token=token)

    monkeypatch.setattr(proof.importlib, "import_module", load)
    stack = proof._stack(proof._parser().parse_args(argv), proof.Calls(60))
    signed.clear()
    stack.reader()
    assert signed == [reads_as]


class _FakeFiles:
    def __init__(self) -> None:
        self.deleted: list[str] = []
        self.keys: list[str] = []

    def files_delete(self, file_id: str) -> None:
        self.deleted.append(file_id)


class _Signed:
    """A signed-in client with the SDK's public upload, the only upload the runner may use."""

    def __init__(self, files: _FakeFiles) -> None:
        self.raw = SimpleNamespace(files=files)
        self.files = files
        self.knowledge: Any = None

    def upload(self, name: str, content: bytes, *, mime: str, purpose: str, idempotency_key: str) -> dict[str, Any]:
        self.files.keys.append(idempotency_key)
        return {"id": f"fil_{len(self.files.keys)}"}

    def __enter__(self) -> _Signed:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _FilesOverHttp:
    """The files service as the SDK's own upload reaches it, over the wire: a ticket, the bytes, then the complete step.
    The complete step of the file named in `fail_complete` is refused, after its ticket and bytes were taken; a file in
    `refuse_delete` is refused its delete."""

    def __init__(self, *, fail_complete: str = "", refuse_delete: frozenset[str] = frozenset()) -> None:
        self.fail_complete, self.refuse_delete = fail_complete, refuse_delete
        self.keys: list[str] = []
        self.deleted: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path.endswith("/v1/files/uploads"):
            self.keys.append(request.headers["idempotency-key"])
            file_id = f"fil_{len(self.keys)}"
            ticket: dict[str, Any] = {
                "fileId": file_id,
                "uploadUrl": f"https://blobs.test/{file_id}",
                "method": "PUT",
                "headers": {},
            }
            return self._ok(ticket)
        if request.method == "PUT":
            return httpx.Response(200)
        if request.method == "POST" and path.endswith("/complete"):
            file_id = path.rsplit("/", 2)[-2]
            if file_id == self.fail_complete:
                return self._refused(503, "unavailable")
            return self._ok({"deduplicated": False, "file": {"id": file_id}})
        if request.method == "DELETE":
            file_id = path.rsplit("/", 1)[-1]
            if file_id in self.refuse_delete:
                return self._refused(409, "in_use")
            self.deleted.append(file_id)
            return httpx.Response(204)
        raise AssertionError(f"the runner called {request.method} {request.url}")

    @staticmethod
    def _ok(data: dict[str, Any]) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": data})

    @staticmethod
    def _refused(status: int, code: str) -> httpx.Response:
        return httpx.Response(status, json={"success": False, "error": {"code": code, "message": f"{code} (test)"}})

    def signed_in(self) -> OpsAI:
        """A new client per sign-in, as the runner makes one: a `with` block closes the one it was given."""
        http = httpx.Client(transport=httpx.MockTransport(self))
        return OpsAI(api_key="ok_test", base_url="https://ops.test", team="team_a", max_retries=0, http=http)


def test_a_run_that_fails_partway_deletes_what_it_uploaded_and_names_a_file_left(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The third upload is ticketed and its bytes stored when its complete step fails, so the files service holds it
    and nothing the runner was handed names it: cleanup must still delete it."""
    for n in range(3):
        (tmp_path / f"d{n}.md").write_text(f"document {n}")
    files = _FilesOverHttp(fail_complete="fil_3", refuse_delete=frozenset({"fil_1"}))
    ids: list[str] = []
    with pytest.raises(OpsError):
        proof._upload(files.signed_in(), sorted(tmp_path.iterdir()), ids)
    proof._delete_files(files.signed_in, ids)
    assert sorted(files.deleted) == ["fil_2", "fil_3"], files.deleted
    assert "fil_1" in capsys.readouterr().out
    # Each run uploads under keys of its own, so a second run is not answered with the files the first one deleted.
    first = set(files.keys)
    proof._upload(_FilesOverHttp().signed_in(), sorted(tmp_path.iterdir()), [])
    again = _FilesOverHttp()
    proof._upload(again.signed_in(), sorted(tmp_path.iterdir()), [])
    assert all(k.startswith("kb-proof-") for k in first) and first.isdisjoint(again.keys)


def _made_base(*_a: Any, **_k: Any) -> dict[str, str]:
    return {"id": "kb_run"}


def _no_rows(*_a: Any) -> list[Any]:
    return []


def _no_wait(*_a: Any) -> dict[str, Any]:
    return {}


def _no_refusal(_m: Any) -> None:
    return None


class _RunKb:
    """The knowledge routes a table run calls, recording the bases it removes."""

    def __init__(self) -> None:
        self.removed: list[str] = []

    def knowledge_bases_add_documents(self, _kb: str, _body: dict[str, Any]) -> dict[str, Any]:
        return {}

    def knowledge_bases_get(self, _kb: str) -> dict[str, Any]:
        return {"attached": [{"source": {"ingest": {"strategies": ["structure"]}}}], "embedding": {}}

    def knowledge_bases_remove(self, kb: str) -> None:
        self.removed.append(kb)


def test_a_table_run_whose_ask_fails_after_the_upload_drops_its_base_and_deletes_its_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for n in range(2):
        (tmp_path / f"d{n}.md").write_text(f"document {n}")
    files, kb = _FakeFiles(), _RunKb()

    def signed_in() -> _Signed:
        ops = _Signed(files)
        ops.raw.kb = kb
        ops.knowledge = SimpleNamespace(add_base=_made_base)
        return ops

    def failed_ask(*_a: Any) -> Any:
        raise RuntimeError("503 unavailable")

    monkeypatch.setattr(proof, "check", _no_rows)
    monkeypatch.setattr(proof, "_answer_models", _no_rows)
    monkeypatch.setattr(proof, "_wait_indexed", _no_wait)
    monkeypatch.setattr(proof, "refusal", _no_refusal)
    monkeypatch.setattr(proof, "_asked", failed_ask)
    counts = {"answer": 0, "embedding": 0, "total": 0}
    stack = proof.Stack(
        {}, {"email": "maya@example.test"}, signed_in, dict, lambda: counts, lambda: None, proof.Calls(60)
    )
    a = SimpleNamespace(base=str(tmp_path), tables=False, alias="default", label=None)
    with pytest.raises(RuntimeError, match="503"):
        proof._table_run(a, "answers", [{"id": "q1", "facts": [], "sets": []}], stack)
    assert kb.removed == ["kb_run"] and sorted(files.deleted) == ["fil_1", "fil_2"]


def test_a_plain_run_over_the_call_cap_is_refused_before_any_sign_in_and_the_default_cap_lets_it_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The plain run asks 54 questions twice; a cap below that refuses it, and the default leaves room for one retry
    of each question, so plain `make kb-proof` still reaches sign-in."""

    def no_sign_in(name: str) -> Any:
        raise AssertionError(f"signed in through {name}")

    monkeypatch.setattr(proof.importlib, "import_module", no_sign_in)
    assert proof.main(["proof.py", "--max-calls", "10"]) == 2
    assert "--max-calls 10" in capsys.readouterr().out
    with pytest.raises(AssertionError, match="signed in"):
        proof.main(["proof.py"])


def test_an_ask_that_would_pass_the_call_cap_is_refused_and_never_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A retried ask is a call too: a cap of 3 sends q1 twice and q2 once, then refuses q2's retry."""
    sent: list[str] = []

    def asked(_ops: Any, _kb: str, q: dict[str, Any], _names: Any, _held: Any) -> Any:
        sent.append(q["id"])
        return _row(q["id"], skipped="timeout")

    monkeypatch.setattr(proof, "_asked", asked)
    monkeypatch.setattr(proof, "RETRY_WAIT_S", 0)
    with pytest.raises(proof.table_eval.Refused, match="--max-calls 3"):
        proof._ask_all(_Session, "kb1", [{"id": "q1"}, {"id": "q2"}], {}, {}, calls=proof.Calls(3))
    assert sent == ["q1", "q1", "q2"]


def test_the_twin_probe_counts_its_asks_against_the_call_cap(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    asked: list[str] = []

    class Kb(_TwinKb):
        def knowledge_bases_query(self, _kb: str, body: dict[str, Any]) -> dict[str, Any]:
            asked.append(body["question"])
            return {"chunks": [{"text": "a passage"}]}

    def signed_in() -> _TwinOps:
        ops = _TwinOps(["structure"], False)
        ops.raw = SimpleNamespace(kb=Kb(["structure"], False))
        return ops

    monkeypatch.setattr(proof, "RESULTS", tmp_path)
    monkeypatch.setattr(proof, "_wait_indexed", _no_wait)
    monkeypatch.setattr(proof, "_answer_models", _no_rows)
    monkeypatch.setattr(proof, "refusal", _no_refusal)
    counts = {"answer": 0, "embedding": 0, "total": 0}
    stack = proof.Stack(
        {}, {"email": "maya@example.test"}, signed_in, dict, lambda: counts, lambda: None, proof.Calls(2)
    )
    with pytest.raises(proof.table_eval.Refused, match="--max-calls 2"):
        proof._twins(SimpleNamespace(label=None, alias="default"), "twins", stack)
    assert len(asked) == 2
