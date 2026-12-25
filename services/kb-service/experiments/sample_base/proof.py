"""Scores the knowledge base query route on the sample base: loads the sample files into a new knowledge base on a
running stack, asks the questions in questions.json (the 54: 43 the base answers, 11 it does not) and counts

  first piece right    the first piece returned holds the passage that answers
  right document       every document the answer rests on is cited, at its page when the question names one
  written answer       the answer written by the answer model holds the expected words
  correct declines     an unanswerable question that got a declined answer
  confident wrong      an unanswerable question that got an answer; it scores below a decline

then prints the median and slowest seconds per question. The set runs twice on the same base; two runs more than 2
points apart are a failed run, reported as such. A stack whose answer model or embedder is scripted, or whose answer
step is skipped on any query, records no score.

    make up OPS_PORT_OFFSET=N OPS_INFRA=shared        (with a real OPENAI_API_KEY in .env)
    make kb-proof OPS_PORT_OFFSET=N [AS=james]

`proof.py --check [BASE_DIR]` needs no stack: it finds each question's passage in the text of the document it names, the
expected words in that passage and each unanswerable question's `absent` term in no document of its project, so a wrong
expected answer cannot enter the set.

The table subset (`--tables`) asks the 24 questions marked `sets: ["tables"]` in questions.json, answered by one table
row each, to check a change to how tables are split with far fewer calls than the whole set. Run it on the stack as
before and as after (the stack's OPS_KB_TABLE_ROWS_DEFAULT), then compare the two result files in .run/kb-proof/:

    make kb-proof ARGS='--tables --retrieval'     the search route: no answer written, runs on scripted models
    make kb-proof ARGS='--tables --answers'       the same 24 asked once on the query route, real models
    make kb-proof ARGS='--twins'                  Swiss franc 1 to 4 on the query route (--retrieval: search route);
                                                  exits 1 when a row misses on a stack that splits rows
    proof.py --compare BEFORE.json AFTER.json     exits 1 when the after run finds fewer table rows, 2 when the runs
                                                  cannot be compared (other embedder, no table row found by either)

Write-up: docs/services/kb-service/experiments/sample-base.md."""

from __future__ import annotations

import argparse
import importlib
import io
import json
import mimetypes
import os
import re
import statistics
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pdfplumber
from docx import Document
from openpyxl import load_workbook
from ops_ai import OpsAI, OpsError
from ops_ai._transport import every_page  # pyright: ignore[reportPrivateUsage]
from pptx import Presentation

QUESTIONS = Path(__file__).with_name("questions.json")
NO_ANSWER = "I could not find that in the knowledge base."
ROOT = Path(__file__).resolve().parents[4]
WAIT_S = 600
ALLOWED_SWING = 2
# Questions a run may leave out (no answer after one retry) and still be scored on the rest.
MAX_LEFT_OUT = 3
RETRY_WAIT_S = 5
ADD_LIMIT = 50
MAX_CENTS_PER_DOCUMENT = 5
SCRIPTED_MODELS = ("fake", "scripted")
PRIVATE_PREFIXES = ("127.", "10.", "192.168.", "localhost", "0.0.0.0")
RESULTS = ROOT / ".run" / "kb-proof"
# A table row as the question set quotes it: its cells joined by this.
CELL_SEP = " | "
# table_eval.py and make_base.py sit beside this file; a test loads this file by path, so the folder joins sys.path.
sys.path.insert(0, str(Path(__file__).parent))
table_eval: Any = importlib.import_module("table_eval")


@dataclass(frozen=True)
class Row:
    id: str
    kind: str  # "answer" for a question the base answers, "decline" for one it does not
    answered: bool
    answer_ok: bool
    cite_ok: bool
    seconds: float
    top_ok: bool = True  # the first piece returned holds the expected passage
    skipped: str = ""  # why the answer step did not run, when it did not
    said: str = ""  # the written answer, for a miss to print
    top: str = ""  # the first piece returned, for a miss to print
    cites: str = ""  # the documents the answer cited, for a miss to print
    reranked: bool = False  # the query route's rerank step ran for this question


def points(rows: list[Row]) -> int:
    """One point for each answer that is right and cited right and each decline; a cited answer to a question the base
    cannot answer costs one, so a confident wrong answer ranks below saying nothing."""
    total = 0
    for r in rows:
        if r.kind == "answer":
            total += int(r.answer_ok and r.cite_ok)
        else:
            total += -1 if r.answered else 1
    return total


def unstable(first: int, second: int, allowed: int = ALLOWED_SWING) -> str | None:
    swing = abs(first - second)
    if swing <= allowed:
        return None
    return f"the same questions scored {first} and then {second}: {swing} points apart, more than {allowed} allowed"


def retried(skipped: str) -> bool:
    """Whether a skipped answer step is asked once more: a timeout or an unavailable model can pass on a second ask;
    an unreadable answer or a missing query model cannot."""
    return skipped == "timeout" or skipped.startswith("model_unavailable")


def measured_in_both(first: list[Row], second: list[Row]) -> tuple[list[Row], list[Row]]:
    """Each run's rows for the questions both runs measured: a question left out of either run counts in neither, so
    the swing compares the same questions."""
    both = {r.id for r in first if not r.skipped} & {r.id for r in second if not r.skipped}
    return [r for r in first if r.id in both], [r for r in second if r.id in both]


def verdict(first: list[Row], second: list[Row], *, spent: float | None, documents: int) -> tuple[int, str]:
    """The exit code and the line that says why: 2 when the answer step was skipped for a reason a retry cannot change,
    or more than MAX_LEFT_OUT questions got no answer after their retry in a run (no score); 1 for a swing, a miss or a
    cost above MAX_CENTS_PER_DOCUMENT; 3 when every check passed but no spend was read (staging keeps its call log
    internal); else 0. The best passage must come first on every question both runs measured."""
    if skipped := [r for r in first + second if r.skipped and not retried(r.skipped)]:
        return 2, f"NOT MEASURABLE: the answer step was skipped on {len(skipped)} queries ({skipped[0].skipped})"
    left_out = max(sum(bool(r.skipped) for r in rows) for rows in (first, second))
    if left_out > MAX_LEFT_OUT:
        return 2, (
            f"NOT MEASURABLE: {left_out} questions got no answer after one retry in a run, "
            f"more than {MAX_LEFT_OUT} allowed"
        )
    first, second = measured_in_both(first, second)
    if swing := unstable(points(first), points(second)):
        return 1, f"FAILED: {swing}"
    if misses := _misses([], first + second):
        return 1, f"FAILED: {misses} question results missed; a flaky miss counts"
    if spent is None:
        return 3, "passed on every question; cost not measured: the stack's model call log was not read"
    cents = spent * 100 / max(documents, 1)
    if cents > MAX_CENTS_PER_DOCUMENT:
        return 1, f"FAILED: the call cost {cents:.1f} cents per document, more than {MAX_CENTS_PER_DOCUMENT} allowed"
    return 0, f"passed: {cents:.1f} cents per document"


def refusal(models: list[dict[str, str]]) -> str | None:
    """Why a stack's models cannot give a score, or None when they are real. A scripted model cannot answer or
    decline, so a score from it says nothing about the knowledge; a base with no embedder searches by words alone."""
    for m in models:
        model = m.get("modelId", "")
        host = urlparse(m.get("baseUrl", "")).hostname or ""
        if m["role"] == "embedding" and model in ("", "none"):
            return (
                f"no score recorded: the knowledge base has no embedding model on alias {m['alias']}; "
                "a score needs a real embedder"
            )
        # A scripted alias is served by the fake provider under the alias's own name, at a private address.
        if model.startswith(SCRIPTED_MODELS) or model == m["alias"] or host.startswith(PRIVATE_PREFIXES):
            return (
                f"no score recorded: the {m['role']} model on alias {m['alias']} is scripted "
                f"({model} at {m.get('baseUrl') or 'a private address'}); "
                "a score needs a real answer model and embedder"
            )
    return None


def _text_of(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in (".md", ".txt"):
        return path.read_text()
    if suffix == ".docx":
        doc = Document(str(path))
        cells = [" | ".join(c.text for c in row.cells) for t in doc.tables for row in t.rows]
        return "\n".join([p.text for p in doc.paragraphs] + cells)
    if suffix == ".xlsx":
        book = load_workbook(path)
        # A sheet is one piece with a row to a line and cells joined by " | ", which is how a question quotes it.
        return "\n".join(
            " | ".join(str(c.value) for c in row if c.value is not None) for sheet in book for row in sheet.iter_rows()
        )
    if suffix == ".pptx":
        deck = Presentation(str(path))
        shapes: list[Any] = [shape for slide in deck.slides for shape in slide.shapes]
        return "\n".join(str(shape.text_frame.text) for shape in shapes if shape.has_text_frame)
    if suffix == ".pdf":
        with pdfplumber.open(io.BytesIO(path.read_bytes())) as pdf:
            return "\n".join(page.extract_text() or "" for page in pdf.pages)
    return ""  # a picture has no text layer; its questions are checked against the facts the picture is drawn from


def _made() -> Any:
    """make_base, which holds the sample documents and the twin probe's table."""
    return importlib.import_module("make_base")


def _picture_facts(project: str) -> str:
    """What make_base draws into a project's pictures, for the questions a text check cannot reach."""
    row = next(p for p in _made().PROJECTS if p["slug"] == project)
    a, b, c = row["parts"]
    return f"{a} {b} {c}"


def _flat(text: str) -> str:
    return " ".join(text.lower().split())


def question_set(which: str = "full") -> list[dict[str, Any]]:
    """The questions a run asks: "full" is the 54 every run scores (a question with no `sets` is in it), "tables" the 24
    of the table subset, and "all" every question in the file, which is what `--check` validates."""
    every: list[dict[str, Any]] = json.loads(QUESTIONS.read_text())["questions"]
    return every if which == "all" else [q for q in every if which in q.get("sets", ["full"])]


def holds(piece_has: str, text: str) -> bool:
    """Whether a piece's text holds the passage a question quotes. A passage written as cells joined by " | " (a table
    row) is held when every cell is in the text on word boundaries, whether the piece is the whole table in that form or
    one row written a cell to a line; any other passage must appear whole. One rule for the file check, the first piece
    and the retrieval check, so a run before and a run after are judged alike."""
    flat = _flat(text)
    if CELL_SEP not in piece_has:
        return _flat(piece_has) in flat
    cells = [c for c in (_flat(c) for c in piece_has.split(CELL_SEP)) if c]
    return all(re.search(rf"(?<![a-z0-9]){re.escape(c)}(?![a-z0-9])", flat) for c in cells)


def _in_file(piece_has: str, flat_text: str, raw_text: str) -> bool:
    """Whether a document's text holds the passage; a row in cells must sit in one line of the file (a table row is one
    line in the text read from it), never in cells gathered from different rows."""
    if CELL_SEP not in piece_has:
        return _flat(piece_has) in flat_text
    return any(holds(piece_has, line) for line in raw_text.splitlines())


def check(base: Path, questions: list[dict[str, Any]] | None = None) -> list[str]:
    """Problems in the question set against the files in `base`: a passage missing from the text of every document the
    question names, an expected answer word the passage does not hold, a term a decline relies on that a document of
    its project holds."""
    asked = questions if questions is not None else question_set("all")
    raw = {f.name: _text_of(f) for f in sorted(base.iterdir())}
    texts = {n: _flat(t) for n, t in raw.items()}
    problems: list[str] = []
    for q in asked:
        for a in q.get("absent", []):
            held = [
                n
                for n, t in texts.items()
                if (a["within"] == "*" or n.startswith(a["within"])) and _flat(a["term"]) in t
            ]
            if held:
                problems.append(f"{q['id']}: the term {a['term']!r} is in {held[0]}, so the question is answerable")
        for fact in q["facts"]:
            missing = [n for n in fact["docs"] if n not in texts]
            if missing:
                problems.append(f"{q['id']}: {missing[0]} is not in the base")
                continue
            passage = _flat(fact["piece_has"])
            found = any(_in_file(fact["piece_has"], texts[n], raw[n]) for n in fact["docs"])
            if not found and fact.get("page"):
                found = passage in _flat(_picture_facts(q["project"]))
            if not found:
                problems.append(f"{q['id']}: {fact['piece_has']!r} is in none of {', '.join(fact['docs'])}")
                continue
            for group in fact["answer_has"]:
                if not any(_flat(alt) in passage for alt in group):
                    problems.append(f"{q['id']}: none of {group} is in the passage {fact['piece_has']!r}")
    return problems


_WORD = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
# Words a sentence adds to a sheet row's measure and figure ("... target is 80 percent" against "... | 80 percent").
_FILLER = frozenset({"the", "is", "a", "an", "of", "and", "to", "target"})


def _key_words(text: str) -> frozenset[str]:
    return frozenset(w for w in _WORD.findall(text.lower()) if w not in _FILLER)


def _states(passage: str, text: str) -> bool:
    """Whether some one line of `text` (a paragraph, a sheet row, a sentence) states the fact `passage` words another
    way, such as a table row against a sentence of meeting notes: it holds every figure of the passage and at least
    70 percent of its other words."""
    need = _key_words(passage)
    figures = {w for w in need if any(c.isdigit() for c in w)}
    return len(need) >= 4 and any(
        figures <= (words := _key_words(line)) and len(need & words) >= 0.7 * len(need) for line in text.splitlines()
    )


def _graded(
    q: dict[str, Any],
    resp: dict[str, Any],
    names: dict[str, str],
    seconds: float,
    held: dict[str, str] | None = None,
) -> Row:
    """One question's result from the query route's answer: the first piece, the documents and pages cited, the
    written answer, and whether the answer step ran. `held` is each file's text by name: a cited document that states
    a fact in other words than the named one (the service-levels sheet against the meeting notes) supports it, and so
    does a first piece that states it so."""
    skipped = str(resp.get("answerSkipped") or "")
    step: dict[str, Any] = resp.get("rerank") or {}
    reranked = bool(step.get("ran"))
    if not q["facts"]:
        declined = bool(resp.get("noAnswer")) or _flat(str(resp.get("answer"))) == _flat(NO_ANSWER)
        said = _flat(str(resp.get("answer")))[:200]
        return Row(
            q["id"], "decline", not declined, False, False, seconds, skipped=skipped, said=said, reranked=reranked
        )
    # Only the passages the written answer names with [n]: the route returns every passage it retrieved as a citation.
    named = {int(n) for n in re.findall(r"\[(\d+)\]", str(resp.get("answer")))}
    cited = [(names.get(c["documentId"]), c.get("page")) for c in resp.get("citations", []) if c.get("n") in named]
    chunks: list[dict[str, Any]] = resp.get("chunks") or []
    first = _flat(str(chunks[0]["text"])) if chunks else ""
    answer = _flat(str(resp.get("answer")))
    facts = q["facts"]
    chunk_text = str(chunks[0]["text"]) if chunks else ""
    top_ok = any(holds(f["piece_has"], chunk_text) or _states(f["piece_has"], chunk_text) for f in facts)
    cited_names = {n for n, _ in cited}
    cite_ok = all(
        any(d in cited_names and (not f.get("page") or (d, f["page"]) in cited) for d in f["docs"])
        # A page the question names is a picture's; only the named document can say it.
        or (not f.get("page") and any(_states(f["piece_has"], (held or {}).get(str(n), "")) for n in cited_names if n))
        for f in facts
    )
    answer_ok = all(any(_flat(alt) in answer for alt in g) for f in facts for g in f["answer_has"]) and not any(
        _flat(w) in answer for f in facts for w in f.get("answer_lacks", [])
    )
    names_cited = ", ".join(sorted({str(n) for n, _ in cited}))
    return Row(
        q["id"], "answer", bool(cited), answer_ok, cite_ok, seconds,
        top_ok=top_ok, skipped=skipped, said=answer[:200], top=first[:160], cites=names_cited,
        reranked=reranked,
    )  # fmt: skip


def _answer_model(models_url: str, token: str, team: str, alias: str) -> dict[str, str]:
    """The answer alias as models-service serves it: the model id and where it is called. Only a person who may see
    provider connections (Security admin, Admin) is shown the model id, so `--inspect-as` names one."""
    m = httpx.Client(base_url=models_url, headers={"Authorization": f"Bearer {token}", "X-Team-Id": team}, timeout=30)
    rows = m.get("/v1/models/aliases", params={"ids": alias}).raise_for_status().json()["data"]["data"]
    if not rows:
        raise SystemExit(f"the stack has no model alias {alias}")
    row = rows[0]
    base = ""
    if row.get("providerId"):
        found = (
            m.get("/v1/models/providers", params={"ids": row["providerId"]}).raise_for_status().json()["data"]["data"]
        )
        base = str(found[0]["baseUrl"]) if found else ""
    if not base:
        shared = m.get("/v1/models/providers/shared")
        base = str(shared.json()["data"].get("baseUrl") or "") if shared.status_code == 200 else ""
    return {"role": "answer", "alias": alias, "modelId": str(row["modelId"]), "baseUrl": base}


def _call_totals(models_url: str, reader: dict[str, str], **filters: str) -> list[dict[str, Any]]:
    """The tenant's calls so far per key, as models-service lists them (the totals span every page), for the calls
    matching `filters` (an alias)."""
    m = httpx.Client(
        base_url=models_url,
        headers={"Authorization": f"Bearer {reader['token']}", "X-Team-Id": reader["team"]},
        timeout=30,
    )
    page = m.get("/v1/models/calls", params={"pageSize": 1, **filters}).raise_for_status().json()["data"]
    return list(page["byKey"])


def _spent(models_url: str, reader: dict[str, str]) -> float:
    """What the tenant's models have cost so far, summed over every key."""
    return sum(float(k["cost"]) for k in _call_totals(models_url, reader))


def _calls(models_url: str, reader: dict[str, str], alias: str) -> int:
    """How many calls the tenant's models have made on one alias so far."""
    return sum(int(k["calls"]) for k in _call_totals(models_url, reader, alias=alias))


def _score_store(offset: str, running: list[str]) -> tuple[str, str]:
    """The database container and name holding the offset stack's cached scores: its own container's `ops_runtime`
    when one runs, else `ops_runtime_<offset>` in the shared container."""
    own = f"ops-runtime-{offset}-postgres-1"
    return (own, "ops_runtime") if own in running else ("ops-runtime-postgres-1", f"ops_runtime_{offset}")


def _clear_scores() -> int:
    """Empties the stack's cached rerank scores so the first call after it asks the model for every one; the number
    cleared."""
    offset = os.environ.get("OPS_PORT_OFFSET", "")
    if not offset:
        # Without an offset the database is the shared one, whose scores belong to every other tenant and stack.
        raise SystemExit("kb-proof --cold needs OPS_PORT_OFFSET: it empties the cached scores of that stack's database")
    listed = subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True, check=True)
    container, db = _score_store(offset, listed.stdout.split())
    sql = "WITH d AS (DELETE FROM kb_rerank_scores RETURNING 1) SELECT count(*) FROM d"
    out = subprocess.run(
        ["docker", "exec", container, "psql", "-U", "ops", "-d", db, "-Atc", sql],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return int(out.stdout.strip().splitlines()[-1])


def _embedder(detail: Any) -> dict[str, str]:
    """The embedding model the base's units were made with, as the base's detail reports it once indexed; the report
    omits it for a stack with no embedding model."""
    held: dict[str, Any] = detail.get("embedding") or {}
    model = str(held["model"]) if held.get("embedded") else ""
    return {"role": "embedding", "alias": "kb-service", "modelId": model or "none", "baseUrl": ""}


def _drop(signed_in: Callable[[], OpsAI], kb_id: str) -> None:
    """Removes the base a run made, so repeated runs leave nothing behind."""
    with signed_in() as ops:
        ops.raw.kb.knowledge_bases_remove(kb_id)


def _wait_indexed(ops: Any, kb_id: str, expected: int) -> dict[str, str]:
    """Each indexed document's id to its file name, once every document has left processing."""
    deadline = time.monotonic() + WAIT_S
    while True:
        rows = every_page(partial(ops.raw.kb.knowledge_bases_list_documents, kb_id))  # a page holds 50 at most
        settled = [r for r in rows if r["status"] not in ("pending", "processing")]
        if len(settled) >= expected or time.monotonic() > deadline:
            not_indexed = [r["path"] for r in rows if r["status"] != "indexed"]
            if not_indexed:
                print(f"not indexed: {', '.join(not_indexed)}")
            return {r["id"]: r["path"] for r in rows}
        time.sleep(3)


# A saved session lasts minutes and a run of the set can outlast it: the questions are asked in batches, each signed in.
BATCH = 10


@dataclass
class Calls:
    """The answer calls a run may make. Every ask takes one, a retried ask and a twin's included, and the call that
    would pass the cap is refused unsent, so --max-calls bounds what a run spends whatever fails along the way."""

    cap: int
    made: int = 0

    def take(self) -> None:
        if self.made >= self.cap:
            raise table_eval.Refused(
                f"refused: the next answer call would pass --max-calls {self.cap} ({self.made} made)"
            )
        self.made += 1


def _ask_all(
    signed_in: Callable[[], OpsAI],
    kb: str,
    asked: list[dict[str, Any]],
    names: dict[str, str],
    held: dict[str, str],
    *,
    calls: Calls,
) -> list[Row]:
    rows: list[Row] = []
    for start in range(0, len(asked), BATCH):
        with signed_in() as signed:
            ops: Any = signed
            for q in asked[start : start + BATCH]:
                calls.take()
                row = _asked(ops, kb, q, names, held)
                if retried(row.skipped):
                    time.sleep(RETRY_WAIT_S)
                    calls.take()
                    row = _asked(ops, kb, q, names, held)
                rows.append(row)
    return rows


def _asked(ops: Any, kb: str, q: dict[str, Any], names: dict[str, str], held: dict[str, str]) -> Row:
    started = time.monotonic()
    resp = ops.raw.kb.knowledge_bases_query(kb, {"question": q["question"]})
    return _graded(q, resp, names, time.monotonic() - started, held)


def figures(rows: list[Row]) -> dict[str, Any]:
    """One pass's counts for the figures file, retrieval apart from the written answer: a right first piece under a
    wrong answer is a retrieval hit and an answer miss."""
    answers = [r for r in rows if r.kind == "answer"]
    secs = [r.seconds for r in rows] or [0.0]
    return {
        "retrieval_hits": sum(r.top_ok for r in answers),
        "correct_answers": sum(r.answer_ok for r in answers),
        "correct_citations": sum(r.cite_ok for r in answers),
        "correct_declines": sum(not r.answered for r in rows if r.kind == "decline"),
        "median_seconds": round(statistics.median(secs), 2),
        "slowest_seconds": round(max(secs), 2),
    }


def _misses(asked: list[dict[str, Any]], rows: list[Row]) -> int:
    """How many results across the runs missed: a wrong first piece, answer or citation, or an answered decline."""
    return sum(_missed(r) for r in rows)


def _missed(r: Row) -> bool:
    if r.kind == "answer":
        return not (r.answer_ok and r.cite_ok and r.top_ok)
    return r.answered


def _report(label: str, asked: list[dict[str, Any]], rows: list[Row]) -> None:
    by = {q["id"]: q for q in asked}
    if out := [r for r in rows if r.skipped]:
        print(f"{label}: left out {len(out)} with no answer after one retry: {', '.join(r.id for r in out)}")
    rows = [r for r in rows if not r.skipped]
    answers = [r for r in rows if r.kind == "answer"]
    declines = [r for r in rows if r.kind == "decline"]
    secs = [r.seconds for r in rows]
    print(f"{label}: {points(rows)} points")
    print(
        f"  first piece right {sum(r.top_ok for r in answers)} of {len(answers)}, "
        f"right document cited {sum(r.cite_ok for r in answers)} of {len(answers)}, "
        f"written answer right {sum(r.answer_ok for r in answers)} of {len(answers)}, "
        f"correct declines {sum(not r.answered for r in declines)} of {len(declines)}, "
        f"confident wrong {sum(r.answered for r in declines)}"
    )
    print(f"  seconds per question: median {statistics.median(secs):.1f}, slowest {max(secs):.1f}")
    notes = [r for r in answers if by[r.id].get("false_decline")]
    # Questions that name their subject in other words than the document do; each must be answered, never declined.
    if notes:
        print(f"  false declines {sum(not r.answered for r in notes)} of {len(notes)}")
    for r in rows:
        if _missed(r):
            why = (
                "answered"
                if r.kind == "decline"
                else f"first piece {'ok' if r.top_ok else 'wrong'}, cite {'ok' if r.cite_ok else 'wrong'}, "
                f"answer {'ok' if r.answer_ok else 'wrong'}"
            )
            print(f"  miss {r.id} {by[r.id]['kind']}: {by[r.id]['question']} ({why})")
            print(f"    said: {r.said}")
            if r.top:
                print(f"    top piece: {r.top}")
                print(f"    cited: {r.cites}; wanted: {', '.join(d for f in by[r.id]['facts'] for d in f['docs'])}")


@dataclass(frozen=True)
class Stack:
    """The running stack a run talks to: where its services are, who asks, and how to sign in again."""

    urls: dict[str, str]
    session: dict[str, str]
    signed_in: Callable[[], OpsAI]
    reader: Callable[[], dict[str, str]]
    counts: Callable[[], dict[str, int]]  # model calls so far on the answer alias and on the embedding alias
    spent: Callable[[], float | None]  # what the tenant's models have cost so far; None where the call log is not read
    calls: Calls


def _stack(a: argparse.Namespace, calls: Calls) -> Stack:
    """Signs in to the stack `--env` names. Staging is refused, before any sign-in, without a team (the role accounts
    belong to several) and with --cold (it empties a local database). Staging keeps models-service's call log internal,
    so a staging run counts no model calls and reads no spend."""
    staging = a.env == "staging"
    if staging and not a.team:
        raise table_eval.Refused("--env staging needs --team: name the team the run acts in")
    if staging and a.cold:
        raise table_eval.Refused("--cold empties a local stack's cached scores; it cannot run with --env staging")
    sys.path.insert(0, str(ROOT / "scripts"))
    api_as: Any = importlib.import_module("api_as")
    urls: dict[str, str] = api_as.addresses(a.env)
    session: dict[str, str] = api_as.token(a.env, a.who, urls)
    if a.cold:
        print(f"score cache rows cleared: {_clear_scores()}")

    def signed_in() -> OpsAI:
        # A saved session lasts minutes, and indexing can outlast it: each phase signs in again.
        who: dict[str, str] = api_as.token(a.env, a.who, urls)
        return OpsAI(base_url=urls["platform"], services=urls, access_token=who["token"], team=a.team or who["team"])

    def reader() -> dict[str, str]:
        # Staging's role accounts have no Security admin; its admin account may read provider connections.
        inspector = a.inspect_as or ("admin" if staging else "security")
        who: dict[str, str] = api_as.token(a.env, inspector, urls)
        return {**who, "team": a.team or who["team"]}

    def counts() -> dict[str, int]:
        if staging:
            return {"answer": 0, "embedding": 0, "total": 0}
        who = reader()
        return {
            "answer": _calls(urls["models"], who, a.alias),
            "embedding": _calls(urls["models"], who, a.embedding_alias),
            "total": sum(int(k["calls"]) for k in _call_totals(urls["models"], who)),
        }

    def spent() -> float | None:
        return None if staging else _spent(urls["models"], reader())

    return Stack(urls, session, signed_in, reader, counts, spent, calls)


def _mode(a: argparse.Namespace, asked: list[dict[str, Any]]) -> str:
    """The run's kind. Raises Refused, before any sign-in, for switches that do not go together and for a run that
    would ask more answer calls than --max-calls. Without --max-calls the cap leaves room for one retry of each planned
    call, and never falls below the default; `a.max_calls` is set to the cap the run keeps to."""
    if a.twins and (a.tables or a.answers):
        raise table_eval.Refused("--twins stands alone; add --retrieval to use the search route")
    if (a.retrieval or a.answers) and not (a.tables or a.twins):
        raise table_eval.Refused("--retrieval and --answers ask the table subset: add --tables")
    if a.retrieval and a.answers:
        raise table_eval.Refused("choose --retrieval (no answer written) or --answers, not both")
    if a.retrieval:
        # The search route writes no answer, so it makes no answer call to cap.
        a.max_calls = a.max_calls or table_eval.DEFAULT_MAX_CALLS
        return "twins-retrieval" if a.twins else "retrieval"
    mode = "twins" if a.twins else "answers" if a.answers else "tables" if a.tables else "full"
    count = len(_made().wire_table()[1]) if a.twins else len(asked)
    passes = 2 if mode in ("tables", "full") else 1
    if a.max_calls is None:
        a.max_calls = max(table_eval.DEFAULT_MAX_CALLS, 2 * count * passes)
    if why := table_eval.over_budget(count, passes, a.max_calls):
        raise table_eval.Refused(why)
    return mode


def _answer_models(stack: Stack, alias: str) -> list[dict[str, str]]:
    """The answer model as models-service serves it, refused when it is scripted: a score from it says nothing."""
    who = stack.reader()
    models = [_answer_model(stack.urls["models"], who["token"], who["team"], alias)]
    if why := refusal(models):
        raise table_eval.Refused(why)
    return models


def _save(
    *,
    mode: str,
    label: str,
    on: bool,
    models: list[dict[str, str]],
    total: int,
    passes: list[dict[str, Any]],
    calls: dict[str, int],
    misses: list[str],
    meaning_ran: bool = False,
    counts: dict[str, int] | None = None,
) -> None:
    """Prints the model calls and writes the run's result file, which `--compare` reads. `counts` is the set's size
    (documents, questions, answerable, unanswerable), which the card's figures quote."""
    held = {m["role"]: m["modelId"] for m in models}
    result = table_eval.record(
        mode=mode, label=label, table_rows=on, embedder=held.get("embedding", ""), answer_model=held.get("answer", ""),
        table_total=total, passes=passes, calls=calls, misses=misses,
    )  # fmt: skip
    result.update(counts or {})
    path = table_eval.write_result(RESULTS, result)
    print(table_eval.calls_line(calls, meaning_ran=meaning_ran))
    print(f"label {label}: the stack splits tables {'into rows' if on else 'as one piece'}; result {path}")


def _upload(ops: Any, files: list[Path], ids: list[str]) -> None:
    """Uploads each file as knowledge source material, adding its id to `ids` as it returns, so a run that fails
    partway still deletes the files before the failure. Each run uploads under keys of its own: the files service
    answers a key it has seen with the file stored under it, which an earlier run may have deleted."""
    run = uuid.uuid4().hex[:12]
    for n, f in enumerate(files):
        try:
            stored: dict[str, Any] = ops.upload(
                f.name,
                f.read_bytes(),
                mime=mimetypes.guess_type(f.name)[0] or "application/octet-stream",
                purpose="knowledge_source",
                idempotency_key=f"kb-proof-{run}-{n}",
            )
        except OpsError as e:
            # A file whose bytes or complete step failed is still held by the files service under its ticket.
            if e.file_id:
                ids.append(e.file_id)
            raise
        ids.append(str(stored["id"]))


def _delete_files(signed_in: Callable[[], OpsAI], ids: list[str]) -> None:
    """Deletes the files a run uploaded. A file the service will not delete is reported and left: the run's result
    stands either way."""
    if not ids:
        return
    left: list[str] = []
    with signed_in() as signed:
        ops: Any = signed
        for file_id in ids:
            try:
                ops.raw.files.files_delete(file_id)
            except Exception as e:
                left.append(f"{file_id} ({e})")
    if left:
        print(f"files not deleted, remove them by hand: {', '.join(left)}")


def _table_run(a: argparse.Namespace, mode: str, asked: list[dict[str, Any]], stack: Stack) -> int:
    """The table subset (or the whole set) against the stack: its documents into a new base, the questions on the search
    route or the query route, the result file."""
    retrieval = mode == "retrieval"
    wanted = table_eval.documents_of(asked)
    files = [f for f in sorted(Path(a.base).iterdir()) if not a.tables or f.name in wanted]
    if problems := check(Path(a.base), asked):
        raise table_eval.Refused("the question set does not match the files:\n" + "\n".join(problems), 1)
    models: list[dict[str, str]] = [] if retrieval else _answer_models(stack, a.alias)
    spent_before, before = stack.spent(), stack.counts()
    with stack.signed_in() as ops:
        base_name = f"Sample project base {time.strftime('%Y-%m-%d %H:%M:%S')}"
        kb_id = str(ops.knowledge.add_base(base_name, owner=stack.session["email"])["id"])
    found: list[dict[str, Any]] = []
    runs: list[list[Row]] = []
    ran: list[str] = []
    skipped: list[str] = []
    ids: list[str] = []
    by = {q["id"]: q for q in asked}
    total = sum("tables" in q.get("sets", []) for q in asked)
    answerable = sum(bool(q["facts"]) for q in asked)
    set_counts = {
        "documents": len(files), "questions": len(asked), "answerable": answerable,
        "unanswerable": len(asked) - answerable,
    }  # fmt: skip
    try:
        with stack.signed_in() as ops:
            _upload(ops, files, ids)
            for start in range(0, len(ids), ADD_LIMIT):  # the route takes at most 50 files at a time
                ops.raw.kb.knowledge_bases_add_documents(kb_id, {"fileIds": ids[start : start + ADD_LIMIT]})
            label, on = table_eval.label_for(a.label, ops.raw.kb.knowledge_bases_get(kb_id))
        with stack.signed_in() as ops:
            names = _wait_indexed(ops, kb_id, len(files))
            models.append(_embedder(ops.raw.kb.knowledge_bases_get(kb_id)))
        if not retrieval and (why := refusal(models)):
            raise table_eval.Refused(why)
        print(f"base {kb_id}: {len(files)} documents; " + "; ".join(f"{m['role']} {m['modelId']}" for m in models))
        indexed = stack.counts()
        if retrieval:
            found, ran, skipped = table_eval.retrieval_hits(
                stack.signed_in, kb_id, asked, names=names, holds=holds, batch=BATCH
            )
        else:
            runs = [
                _ask_all(stack.signed_in, kb_id, asked, names, {f.name: _text_of(f) for f in files}, calls=stack.calls)
                for _ in range(1 if mode == "answers" else 2)
            ]
    finally:
        # The base goes first: a file a base still holds cannot be deleted.
        try:
            _drop(stack.signed_in, kb_id)
        finally:
            _delete_files(stack.signed_in, ids)
    after = stack.counts()
    if retrieval:
        hit = sum(h["hit"] for h in found)
        print(
            f"retrieval, {len(asked)} questions on the search route (no answer written, no rerank, no rewrite): "
            f"right row in the first {table_eval.RETRIEVAL_TOP} pieces {hit} of {len(asked)}, "
            f"first piece {sum(h['place'] == 1 for h in found)} of {len(asked)}"
        )
        lanes = f"lanes ran: {', '.join(ran) or 'none'}; skipped: {', '.join(skipped) or 'none'}"
        print(f"embedder {models[-1]['modelId']}; {lanes}")
        misses = [h["id"] for h in found if not h["hit"]]
        for h in found:
            if not h["hit"]:
                print(f"  miss {h['id']}: {by[h['id']]['question']} (pieces from: {', '.join(h['from'])})")
        passes = [{"points": None, "table_hits": hit}]
        calls = table_eval.calls_in(before, indexed, after, 0, 0)
        code = 0
    else:
        for n, rows in enumerate(runs, 1):
            _report(f"run {n}" if len(runs) > 1 else "answers", asked, rows)
        every = [r for rows in runs for r in rows]
        scored = list(measured_in_both(runs[0], runs[1])) if len(runs) == 2 else [[r for r in runs[0] if not r.skipped]]
        passes = [
            {
                "points": points(rows),
                "table_hits": sum(r.top_ok for r in rows if "tables" in by[r.id].get("sets", [])),
                **figures(rows),
            }
            for rows in scored
        ]
        misses = sorted({r.id for rows in scored for r in rows if _missed(r)})
        calls = table_eval.calls_in(
            before, indexed, after, sum(not r.skipped for r in every), sum(r.reranked for r in every)
        )
        if mode == "answers":
            skipped_rows = [r for r in every if r.skipped]
            code, line = (
                (2, f"NOT MEASURABLE: the answer step was skipped on {len(skipped_rows)} queries")
                if skipped_rows
                else (0, "measured")
            )
        else:
            spent_after = stack.spent()
            spent = None if spent_before is None or spent_after is None else spent_after - spent_before
            code, line = verdict(runs[0], runs[1], spent=spent, documents=len(files))
        print(line)
        if code == 2:
            # A run that is not measurable keeps its figures, so the card can say why, and records no score.
            passes = [{**p, "points": None} for p in passes]
    _save(
        mode=mode, label=label, on=on, models=models, total=total, passes=passes, calls=calls, misses=misses,
        meaning_ran="meaning" in ran, counts=set_counts,
    )  # fmt: skip
    return code


def _twins(a: argparse.Namespace, mode: str, stack: Stack) -> int:
    """The number-twin probe: a table whose rows differ only by a number goes into a new base as a written page, as
    uc-985 does, and each of Swiss franc 1 to 4 must come back with its own row whole as the first passage."""
    retrieval = mode == "twins-retrieval"
    text, fees = _made().wire_table()
    models: list[dict[str, str]] = [] if retrieval else _answer_models(stack, a.alias)
    before = stack.counts()
    with stack.signed_in() as ops:
        base_name = f"Wire twins {time.strftime('%Y-%m-%d %H:%M:%S')}"
        kb_id = str(ops.knowledge.add_base(base_name, owner=stack.session["email"])["id"])
    firsts: dict[str, str] = {}
    written = reranked = 0
    try:
        with stack.signed_in() as ops:
            ops.knowledge.add_page(kb_id, "Wire cut-offs", text)
            label, on = table_eval.label_for(a.label, ops.raw.kb.knowledge_bases_get(kb_id))
        with stack.signed_in() as ops:
            _wait_indexed(ops, kb_id, 1)
            models.append(_embedder(ops.raw.kb.knowledge_bases_get(kb_id)))
        if not retrieval and (why := refusal(models)):
            raise table_eval.Refused(why)
        indexed = stack.counts()
        with stack.signed_in() as ops:
            for name in fees:
                question = table_eval.TWIN_QUESTION.format(name=name)
                if retrieval:
                    pieces = ops.raw.kb.knowledge_bases_search({"kbIds": [kb_id], "question": question})["passages"]
                else:
                    stack.calls.take()
                    reply = ops.raw.kb.knowledge_bases_query(kb_id, {"question": question})
                    if skip := reply.get("answerSkipped"):
                        raise table_eval.Refused(f"NOT MEASURABLE: the answer step was skipped ({skip})")
                    pieces, written = reply["chunks"], written + 1
                    reranked += bool((reply.get("rerank") or {}).get("ran"))
                firsts[name] = str(pieces[0]["text"]) if pieces else ""
    finally:
        _drop(stack.signed_in, kb_id)
    right = {name: table_eval.holds_row(first, name, fees, _made().WIRE_NOTE) for name, first in firsts.items()}
    for name, ok in right.items():
        print(
            f"  {name}: the first passage is that row whole"
            if ok
            else f"  miss {name}: the first passage is {firsts[name][:160]!r}"
        )
    route = "search route" if retrieval else "query route"
    print(f"twins, {route}: first passage right {sum(right.values())} of {len(right)}")
    calls = table_eval.calls_in(before, indexed, stack.counts(), written, reranked)
    passes = [{"points": None, "table_hits": sum(right.values())}]
    misses = [n for n, ok in right.items() if not ok]
    _save(mode=mode, label=label, on=on, models=models, total=len(right), passes=passes, calls=calls, misses=misses)
    # The before leg runs on a stack that splits no rows and misses by construction; --compare judges the two legs.
    return 1 if misses and on else 0


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    ap.add_argument("base", nargs="?", default=str(ROOT / ".run" / "sample-base"))
    ap.add_argument("--as", dest="who", default="james")
    ap.add_argument("--env", choices=("local", "staging"), default="local", help="the stack the run signs in to")
    ap.add_argument("--team", help="the team the run acts in; required on staging")
    ap.add_argument("--cold", action="store_true", help="empty the cached rerank scores before the first run")
    ap.add_argument("--check", action="store_true", help="check the question set against the files; no stack")
    ap.add_argument(
        "--inspect-as",
        help="who reads the models, a Security admin or Admin (default: security locally, admin on staging)",
    )
    ap.add_argument(
        "--alias", default="default", help="the model alias kb-service writes answers on (its OPS_KB_QUERY_ALIAS)"
    )
    ap.add_argument(
        "--embedding-alias", default="bank-embed", help="the alias kb-service embeds on (its OPS_EMBEDDING_ALIAS)"
    )
    ap.add_argument("--tables", action="store_true", help="ask only the 24 table questions")
    ap.add_argument("--retrieval", action="store_true", help="with --tables or --twins: the search route, no answer")
    ap.add_argument("--answers", action="store_true", help="with --tables: ask once and count the model calls")
    ap.add_argument("--twins", action="store_true", help="Swiss franc 1 to 4: the first passage must be the asked row")
    ap.add_argument(
        "--max-calls",
        type=int,
        help="the most answer calls a run may make, retries included (default: one retry of each planned call)",
    )
    ap.add_argument(
        "--label", choices=("before", "after"), help="the side of OPS_KB_TABLE_ROWS_DEFAULT the stack is on"
    )
    ap.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"), help="compare two result files; no stack")
    return ap


def main(argv: list[str]) -> int:
    a = _parser().parse_args(argv[1:])
    if a.compare:
        return int(table_eval.compare_files(Path(a.compare[0]), Path(a.compare[1])))
    if a.check:
        problems = check(Path(a.base))
        print("\n".join(problems) or "every question's quote and answer is in its document's text")
        return 1 if problems else 0
    asked = question_set("tables" if a.tables else "full")
    try:
        mode = _mode(a, asked)
        stack = _stack(a, Calls(a.max_calls))
        return _twins(a, mode, stack) if a.twins else _table_run(a, mode, asked, stack)
    except table_eval.Refused as stop:
        print(stop)
        return int(stop.code)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
