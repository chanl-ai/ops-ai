"""The sample base's proof runner: what it refuses to score, how it weighs a confident wrong answer, when it calls two
runs unstable, that every question's expected answer is in the text of the document it names, and what its rebuild mode
(`--rebuild`) refuses, fails on, prints and cleans up."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import re
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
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


PIECES_OFF, PIECES_ON = 3, 7  # what a document holds with its tables kept whole, and with each row a piece
SYNC_SECONDS = 29.0
REBUILD_SECONDS = (81.5, 55.5)  # 137 seconds in all, over two runs


class _Service:
    """The knowledge routes `proof.py --rebuild` may call, answered as one service does. A base makes its documents
    source on the first add, built with table rows off (a deployed host's default). Saving `table_rows` among that
    source's steps starts two rebuild runs, the second as the first ends, as a save made while one runs does. A run
    reads `running` until its third look, and a base cannot be removed while one runs. The run in the PATCH reply and
    the runs listed are the same runs; `chunkCount` is the same on every route that shows it.

    `starts` False answers the save with no run (every item is already built under the new steps); `rebuilds` False
    runs them over documents it leaves as they were; `fails` ends a run failed; `reading` leaves that many documents
    (taken from the first run to end) still reading, as picture PDFs can, while the run ends success; `breaks_on_add`
    takes the service down once the base exists."""

    def __init__(
        self,
        *,
        embedder: str = "text-embedding-3-small",
        starts: bool = True,
        rebuilds: bool = True,
        fails: bool = False,
        reading: int = 0,
        breaks_on_add: bool = False,
    ) -> None:
        self.embedder, self.starts, self.rebuilds, self.fails = embedder, starts, rebuilds, fails
        self.reading = reading
        self.breaks_on_add = breaks_on_add
        self.made: list[str] = []  # every base made
        self.bases: dict[str, dict[str, Any]] = {}
        self.sources: dict[str, dict[str, Any]] = {}
        self.docs: dict[str, dict[str, Any]] = {}
        self.files: dict[str, str] = {}
        self.runs: list[dict[str, Any]] = []
        self.waiting: list[tuple[float, list[str]]] = []  # rebuild runs not yet started: seconds, documents
        self.turned_on: list[dict[str, Any]] = []  # each save that put table_rows among a source's steps
        self.clock = 0.0
        self.looks = 0

    def _at(self, seconds: float) -> str:
        return (datetime(2026, 12, 19, 10, tzinfo=UTC) + timedelta(seconds=seconds)).isoformat()

    def _view(self, run: dict[str, Any]) -> dict[str, Any]:
        done = run["status"] != "running"
        return {
            "id": run["id"], "sourceId": run["source"], "trigger": run["trigger"], "status": run["status"],
            "counts": dict(run["counts"]), "startedAt": self._at(run["start"]),
            "durationSec": run["seconds"] if done else 0.0,
            "finishedAt": self._at(run["start"] + run["seconds"]) if done else None,
        }  # fmt: skip

    def _begin(self, source: str, trigger: str, seconds: float, ids: list[str]) -> dict[str, Any]:
        counts = {"total": len(ids), "checked": 0, "rebuilt": 0, "reading": 0, "failed": 0, "skipped": 0}
        run = {
            "id": f"run_{len(self.runs) + 1}", "source": source, "trigger": trigger, "seconds": seconds,
            "start": self.clock, "docs": ids, "looks": 0, "status": "running", "counts": counts,
        }  # fmt: skip
        self.runs.append(run)
        return run

    def _end(self, run: dict[str, Any]) -> None:
        outcome = "failed" if self.fails else "rebuilt" if self.rebuilds else "skipped"
        held = min(self.reading, len(run["docs"])) if outcome == "rebuilt" else 0
        self.reading -= held
        done = len(run["docs"])
        run["counts"] = {**run["counts"], "checked": done, outcome: done - held, "reading": held}
        run["status"] = "failed" if self.fails else "success"
        if outcome == "rebuilt":
            for doc in run["docs"][held:]:
                self.docs[doc]["chunkCount"] = PIECES_ON
        self.clock += run["seconds"]
        if self.waiting and not self.fails:
            self._begin(run["source"], "settings", *self.waiting.pop(0))

    def _look(self) -> None:
        """Every look at the runs moves the running one on."""
        self.looks += 1
        assert self.looks < 200, "the proof looked at the runs 200 times and they are still not done"
        running = next((r for r in self.runs if r["status"] == "running"), None)
        if running is not None:
            running["looks"] += 1
            if running["looks"] >= 3:
                self._end(running)

    def _source(self, source_id: str) -> dict[str, Any]:
        return {"id": source_id, "ingest": {"strategies": list(self.sources[source_id]["strategies"])}}

    def _rows(self, source_id: str | None) -> dict[str, Any]:
        rows = [{"id": d, **row} for d, row in self.docs.items() if row["sourceId"] == source_id]
        return {"data": rows, "pagination": {"page": 1, "hasNext": False}}

    def add_base(self, name: str, *, owner: str) -> dict[str, Any]:
        kb_id = f"kb_{len(self.made) + 1}"
        self.made.append(kb_id)
        self.bases[kb_id] = {"name": name, "owner": owner, "source": None}
        return {"id": kb_id}

    def upload(self, name: str, _data: bytes, *, mime: str, purpose: str) -> dict[str, Any]:
        del mime, purpose
        self.files[f"file_{len(self.files) + 1}"] = name
        return {"id": f"file_{len(self.files)}"}

    def knowledge_bases_add_documents(self, kb_id: str, body: dict[str, Any]) -> dict[str, Any]:
        if self.breaks_on_add:
            raise ConnectionError("kb-service is down")
        assert len(body["fileIds"]) <= 50, "the route takes at most 50 files at a time"
        base = self.bases[kb_id]
        if base["source"] is None:
            base["source"] = f"src_{len(self.sources) + 1}"
            self.sources[base["source"]] = {"strategies": ["structure", "context_headers"]}
        ids: list[str] = []
        for file_id in body["fileIds"]:
            ids.append(f"doc_{len(self.docs) + 1}")
            self.docs[ids[-1]] = {
                "sourceId": base["source"], "path": self.files[file_id], "status": "indexed", "chunkCount": PIECES_OFF,
            }  # fmt: skip
        run = self._begin(base["source"], "manual", SYNC_SECONDS, ids)
        run["status"], run["counts"] = "success", {"total": len(ids), "upserted": len(ids)}
        self.clock += SYNC_SECONDS
        return {"sourceId": base["source"], "files": [{"fileId": f} for f in body["fileIds"]], "run": self._view(run)}

    def knowledge_bases_get(self, kb_id: str) -> dict[str, Any]:
        source = self.bases[kb_id]["source"]
        pieces = sum(d["chunkCount"] for d in self.docs.values() if d["sourceId"] == source)
        return {
            "id": kb_id,
            "attached": [{"source": self._source(source)}] if source else [],
            "embedding": {"model": self.embedder, "width": 1536, "embedded": pieces, "units": pieces},
        }

    def knowledge_bases_list_documents(self, kb_id: str, **_query: Any) -> dict[str, Any]:
        return self._rows(self.bases[kb_id]["source"])

    def sources_list_items(self, source_id: str, **_query: Any) -> dict[str, Any]:
        return self._rows(source_id)

    def items_get(self, item_id: str) -> dict[str, Any]:
        return {"id": item_id, **self.docs[item_id]}

    def sources_get(self, source_id: str) -> dict[str, Any]:
        self._look()
        mine = [self._view(r) for r in reversed(self.runs) if r["source"] == source_id]
        return {
            **self._source(source_id),
            "running": next((r for r in mine if r["status"] == "running"), None),
            "recentRuns": mine,
            "itemCount": len(self._rows(source_id)["data"]),
        }

    def sources_list_runs(self, source_id: str, **_query: Any) -> dict[str, Any]:
        self._look()
        mine = [self._view(r) for r in reversed(self.runs) if r["source"] == source_id]  # newest first
        return {"data": mine, "pagination": {"page": 1, "hasNext": False}}

    def sources_get_run(self, run_id: str) -> dict[str, Any]:
        self._look()
        return self._view(next(r for r in self.runs if r["id"] == run_id))

    def sources_update(self, source_id: str, body: dict[str, Any]) -> dict[str, Any]:
        source = self.sources[source_id]
        ingest: dict[str, Any] = body.get("ingest") or {}
        steps: list[str] | None = ingest.get("strategies")
        newly = steps is not None and "table_rows" in steps and "table_rows" not in source["strategies"]
        source["strategies"] = list(steps if steps is not None else source["strategies"])
        rebuild = None
        if newly:
            self.turned_on.append(body)
        if newly and self.starts:
            ids = [d for d, row in self.docs.items() if row["sourceId"] == source_id]
            cut = len(ids) * 2 // 3
            self.waiting = [(REBUILD_SECONDS[0], ids[:cut]), (REBUILD_SECONDS[1], ids[cut:])]
            rebuild = self._view(self._begin(source_id, "settings", *self.waiting.pop(0)))
        return {**self._source(source_id), "rebuild": rebuild}

    def _busy(self, source_id: str | None) -> None:
        if any(r["source"] == source_id and r["status"] == "running" for r in self.runs):
            raise RuntimeError("409 source_busy: a rebuild is running on this source")

    def sources_remove(self, source_id: str) -> None:
        self._busy(source_id)
        self.sources.pop(source_id)
        self.docs = {d: row for d, row in self.docs.items() if row["sourceId"] != source_id}

    def knowledge_bases_remove(self, kb_id: str) -> None:
        source = self.bases[kb_id]["source"]
        self._busy(source)
        del self.bases[kb_id]
        if source in self.sources:
            self.sources_remove(source)


class _Ops:
    """The client a rebuild run signs in with, answering from one service."""

    def __init__(self, service: _Service) -> None:
        self.knowledge = SimpleNamespace(add_base=service.add_base)
        self.raw = SimpleNamespace(kb=service)
        self.upload = service.upload

    def __enter__(self) -> _Ops:
        return self

    def __exit__(self, *_: object) -> None:
        return None


def _says(out: str, number: str, word: str) -> bool:
    """Whether some printed line holds the number (not inside a longer figure) beside the word."""
    return any(word in line and re.search(rf"(?<![\d.]){number}(?:\.0+)?(?![\d.])", line) for line in out.splitlines())


@pytest.fixture
def rebuild(monkeypatch: pytest.MonkeyPatch, built: Path) -> Callable[[_Service], int]:
    """`proof.main` run with `--rebuild` over the 48-document base against a service, as `make kb-proof` runs it; only
    the stack it signs in to is replaced. Waiting is not slept and model calls are answered at the HTTP edge."""
    naps: list[float] = []

    def nap(seconds: float) -> None:
        naps.append(seconds)
        assert len(naps) < 500, "the proof keeps waiting and nothing it asks the service changes"

    def models(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": {"byKey": [{"cost": 0.01, "calls": 10}]}})

    real = httpx.Client
    monkeypatch.setattr(time, "sleep", nap)

    def client(**kwargs: Any) -> httpx.Client:
        return real(transport=httpx.MockTransport(models), **kwargs)

    monkeypatch.setattr(httpx, "Client", client)

    def run(service: _Service) -> int:
        stack = proof.Stack(
            {"models": "http://models.test", "platform": "http://platform.test"},
            {"email": "maya@example.test"},
            lambda: _Ops(service),
            lambda: {"token": "t", "team": "team"},
            lambda: {"answer": 0, "embedding": 0, "total": 0},
        )

        def stack_of(_args: object) -> Any:
            return stack

        monkeypatch.setattr(proof, "_stack", stack_of)
        try:
            return proof.main(["proof.py", str(built), "--rebuild"])
        except SystemExit as stop:
            pytest.fail(f"proof.main exited with {stop.code!r} instead of returning a code")

    return run


def test_a_scripted_embedder_is_refused_before_the_rows_are_turned_on(
    rebuild: Callable[[_Service], int], capsys: pytest.CaptureFixture[str]
) -> None:
    """Rows rebuilt over a scripted embedder time nothing real: exit 2 with the reason, no rebuild started, no time."""
    service = _Service(embedder="scripted-embed")
    code = rebuild(service)
    out = capsys.readouterr().out
    assert code == 2 and "scripted" in out, (code, out)
    assert service.turned_on == [], "the rows were turned on over a scripted embedder"
    assert not _says(out, "137", "second"), out


def test_a_rebuild_that_never_started_or_rebuilt_nothing_fails_and_prints_no_time(
    rebuild: Callable[[_Service], int], capsys: pytest.CaptureFixture[str]
) -> None:
    """A save over sources already built under the new steps starts no run, so the only run listed is the first sync; a
    run that rebuilt no document is no rebuild. Either is exit 1, never a time (exit 2 stays for a run that cannot be
    measured here)."""
    for service in (_Service(starts=False), _Service(rebuilds=False)):
        code = rebuild(service)
        out = capsys.readouterr().out
        assert service.turned_on, "the proof never turned the rows on"
        assert code == 1, (code, out)
        assert not _says(out, "137", "second"), out


def test_a_rebuild_that_left_a_document_reading_fails_prints_no_time_and_says_how_many(
    rebuild: Callable[[_Service], int], capsys: pytest.CaptureFixture[str]
) -> None:
    """Both runs end success and most documents are rebuilt, but one is still reading: the seconds and pieces would
    time part of the base. Exit 1 unless every document rebuilt, with the count still reading printed and no time."""
    service = _Service(reading=1)
    code = rebuild(service)
    out = capsys.readouterr().out
    assert service.turned_on, "the proof never turned the rows on"
    assert code == 1, (code, out)
    assert not _says(out, "137", "second"), out
    assert _says(out, "1", "reading"), out


def test_the_printed_seconds_and_pieces_come_from_every_rebuild_run_and_the_store(
    rebuild: Callable[[_Service], int], capsys: pytest.CaptureFixture[str], built: Path
) -> None:
    """The first look at the first run reads 0 seconds, the clock reads about none, the first sync took 29 and the two
    rebuild runs 81.5 and 55.5: 137 seconds is the runs'. Each document holds 7 pieces once its run ends, so the base's
    count is read after the second run (after the first, a third of the documents still hold 3). The base is gone
    after."""
    service = _Service()
    code = rebuild(service)
    out = capsys.readouterr().out
    documents = len(list(built.iterdir()))
    assert code == 0, (code, out)
    assert _says(out, "137", "second"), out
    assert _says(out, str(documents * PIECES_ON), "piece"), out
    assert service.made and service.bases == {} and service.sources == {}, "the base was left behind"


def test_the_base_is_dropped_when_the_run_is_refused_fails_or_cannot_go_on(
    rebuild: Callable[[_Service], int], capsys: pytest.CaptureFixture[str]
) -> None:
    """A scripted embedder (refused), a rebuild that ends failed, and a service that goes down after the base is made
    each leave no base and no source behind, whatever the proof then returns or raises."""
    for service in (_Service(embedder="scripted-embed"), _Service(fails=True), _Service(breaks_on_add=True)):
        with contextlib.suppress(ConnectionError):
            rebuild(service)
        capsys.readouterr()
        assert service.made, "the proof never made the base"
        assert service.bases == {} and service.sources == {}, f"left behind: {service.bases} {service.sources}"
