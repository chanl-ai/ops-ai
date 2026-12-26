"""The table subset of the sample base eval: what a run may cost, the retrieval check that writes no answer, the
number-twin probe's pass test, and the result files a before and an after run are compared by. proof.py scores the
answers; this file holds what is checked without one, and imports nothing from it (proof.py hands in its matcher).

    proof.py --tables --retrieval [--label before|after]     24 questions on the search route, no answer written
    proof.py --tables --answers   [--label before|after]     the same 24 asked once on the query route
    proof.py --twins              [--label before|after]     Swiss franc 1 to 4 on the query route
    proof.py --compare BEFORE.json AFTER.json                prints both runs; exits 1 if the after run finds fewer

Write-up: docs/services/kb-service/experiments/sample-base.md."""

from __future__ import annotations

import json
import statistics
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

# The retrieval check counts a question as found when its row is among the first pieces the search route returns.
RETRIEVAL_TOP = 3
# What the answer modes may ask before they refuse to start; a run of the 24 table questions once is 24.
DEFAULT_MAX_CALLS = 60
TWIN_QUESTION = "what is the fee for a {name} wire"


class Refused(Exception):
    """A run that cannot go on here, with the exit code it ends on: 2 for a stack or a switch that gives no score."""

    def __init__(self, why: str, code: int = 2) -> None:
        super().__init__(why)
        self.code = code


def documents_of(asked: list[dict[str, Any]]) -> set[str]:
    """The files a set of questions rests on; the table subset loads only these."""
    return {d for q in asked for f in q["facts"] for d in f["docs"]}


def over_budget(asked: int, passes: int, max_calls: int) -> str | None:
    """Why a run is refused before it signs in: `asked` questions, `passes` times each, is one answer call apiece."""
    calls = asked * passes
    if calls <= max_calls:
        return None
    return (
        f"refused: {asked} questions asked {passes} time{'s' if passes != 1 else ''} is {calls} answer calls, "
        f"more than --max-calls {max_calls}"
    )


def _places(
    q: dict[str, Any], top: list[dict[str, Any]], names: dict[str, str], holds: Callable[[str, str], bool]
) -> list[int | None]:
    """For each fact of the question, the place (from 1) of the first of the pieces `top` that holds it and comes from a
    document the fact names; None when no piece does."""
    return [
        next(
            (
                n
                for n, p in enumerate(top, 1)
                if names.get(p["itemId"]) in f["docs"] and holds(f["piece_has"], p["text"])
            ),
            None,
        )
        for f in q["facts"]
    ]


def retrieval_hits(
    signed_in: Callable[[], Any],
    kb_id: str,
    asked: list[dict[str, Any]],
    *,
    names: dict[str, str],
    holds: Callable[[str, str], bool],
    batch: int,
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Each question on the search route (no answer written, no rerank or rewrite): whether its row is among the first
    RETRIEVAL_TOP pieces, where, and from which documents; then the lanes that ran and those that were skipped, as the
    replies named them. A session lasts minutes, so each batch signs in again."""
    found: list[dict[str, Any]] = []
    ran: set[str] = set()
    skipped: set[str] = set()
    mapped = 0
    for start in range(0, len(asked), batch):
        with signed_in() as ops:
            for q in asked[start : start + batch]:
                reply = ops.raw.kb.knowledge_bases_search({"kbIds": [kb_id], "question": q["question"]})
                top: list[dict[str, Any]] = reply["passages"][:RETRIEVAL_TOP]
                places = _places(q, top, names, holds)
                found.append(
                    {
                        "id": q["id"],
                        "hit": all(p is not None for p in places),
                        "place": places[0],
                        "from": [names.get(p["itemId"], "unknown") for p in top],
                    }
                )
                mapped += sum(p["itemId"] in names for p in top)
                ran.update(reply["lanes"]["ran"])
                skipped.update(f"{s['lane']}: {s['reason']}" for s in reply["lanes"]["skipped"])
    if not mapped:
        # A passage whose document is not in `names` can never match, so every run would score 0 alike and a compare
        # of two of them would pass.
        raise Refused("NOT MEASURABLE: no passage the search returned belongs to a document the run loaded")
    return found, sorted(ran), sorted(skipped)


def holds_row(text: str, name: str, fees: dict[str, str], note: str) -> bool:
    """The passage is the row `name` whole, from its first cell to its last (`note` is the last cell's text), with that
    row's fee and neither another asked row's name nor its fee."""
    others = [n for n in fees if n != name]
    after_fee = text.split(fees[name], 1)[1] if fees[name] in text else ""
    return name in text and note in after_fee and not any(o in text or fees[o] in text for o in others)


def label_for(given: str | None, detail: dict[str, Any]) -> tuple[str, bool]:
    """The run's label and whether the stack splits tables into rows. The stack's answer is in the file source the run
    just made: its saved steps are the defaults the stack gave it (OPS_KB_TABLE_ROWS_DEFAULT), so a run reports which
    side of the switch it measured. A `given` label that contradicts them is refused before anything is asked."""
    steps: list[list[str]] = [s["source"]["ingest"]["strategies"] for s in detail.get("attached", [])]
    if not steps:
        raise Refused("the run's source reports no split steps, so the stack's table rows switch cannot be read")
    on = any("table_rows" in s for s in steps)
    derived = "after" if on else "before"
    if given and given != derived:
        raise Refused(
            f"--label {given}, but this stack splits tables {'into rows' if on else 'as one piece'} "
            f"(the run's source holds the steps {', '.join(steps[0])}); set OPS_KB_TABLE_ROWS_DEFAULT "
            f"{'false' if given == 'before' else 'true'} on the stack, restart kb-service, and run again"
        )
    return given or derived, on


def calls_in(
    before: dict[str, int], indexed: dict[str, int], after: dict[str, int], answers_written: int, reranked: int
) -> dict[str, int]:
    """Real model calls as models-service lists them, per alias: while asking, and while the documents were indexed,
    with the answers the replies say were written and the rerank steps that ran. The answer alias also serves rerank,
    so its count is answers plus rerank; the embedding alias serves the question and each piece. `other_alias` is what
    every alias together made beyond those two (a source's own ingest model, a mistyped --embedding-alias)."""
    asking = {k: after[k] - indexed[k] for k in ("answer", "embedding", "total")}
    indexing = {k: indexed[k] - before[k] for k in ("answer", "embedding", "total")}
    return {
        "answer_alias": asking["answer"],
        "embedding_alias": asking["embedding"],
        "other_alias": asking["total"] - asking["answer"] - asking["embedding"],
        "answer_alias_indexing": indexing["answer"],
        "embedding_alias_indexing": indexing["embedding"],
        "other_alias_indexing": indexing["total"] - indexing["answer"] - indexing["embedding"],
        "answers_written": answers_written,
        "reranked": reranked,
    }


def calls_line(c: dict[str, int], *, meaning_ran: bool = False) -> str:
    """The calls on one line, and a warning when questions were embedded but no call was counted on the embedding
    alias: the alias name is then the likely mistake, and the counts above are not to be trusted."""
    line = (
        f"model calls: asking {c['answer_alias']} on the answer alias (answers and rerank), "
        f"{c['embedding_alias']} on the embedding alias and {c['other_alias']} on other aliases; indexing "
        f"{c['answer_alias_indexing']}, {c['embedding_alias_indexing']} and {c['other_alias_indexing']}; "
        f"{c['answers_written']} answers written, rerank ran on {c['reranked']}"
    )
    if c["embedding_alias"] == 0 and (meaning_ran or c["answers_written"]):
        line += (
            "\nWARNING: questions were embedded but none was counted on the embedding alias; check --embedding-alias"
        )
    return line


def record(
    *,
    mode: str,
    label: str,
    table_rows: bool | None,
    embedder: str,
    answer_model: str,
    table_total: int,
    passes: list[dict[str, Any]],
    calls: dict[str, int],
    misses: list[str],
) -> dict[str, Any]:
    """What one run leaves for `--compare`: `passes` holds, per pass over the questions, `points` (None when no answer
    was scored) and `table_hits`; `calls` holds the listing's per-alias counts and the answers the replies report."""
    return {
        "mode": mode,
        "label": label,
        "table_rows": table_rows,
        "embedder": embedder,
        "answer_model": answer_model,
        "table_total": table_total,
        "passes": passes,
        "calls": calls,
        "misses": misses,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def write_result(folder: Path, result: dict[str, Any]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{result['label']}-{result['mode']}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(result, indent=1) + "\n")
    return path


def _mean(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None


def _describe(name: str, r: dict[str, Any]) -> str:
    points = _mean([p["points"] for p in r["passes"] if p.get("points") is not None])
    c: dict[str, int] = r.get("calls", {})
    rows = {True: "on", False: "off", None: "unknown"}[r.get("table_rows")]
    return (
        f"{name} ({r.get('label', '?')}, {r['mode']}, table rows {rows}, embedder {r.get('embedder') or 'unknown'}): "
        f"points {'n/a' if points is None else f'{points:g}'}, table hits {_hits(r):g} of {r['table_total']}; "
        f"answers written {c.get('answers_written', 0)}, reranked {c.get('reranked', 0)}, calls on the answer alias "
        f"{c.get('answer_alias', 0)} and on the embedding alias {c.get('embedding_alias', 0)}"
    )


def _hits(r: dict[str, Any]) -> float:
    return statistics.fmean(p["table_hits"] for p in r["passes"])


def compare(before: dict[str, Any], after: dict[str, Any]) -> tuple[int, list[str]]:
    """The exit code and the lines for two runs: 2 when they are not the same kind of run (a table hit means a different
    thing on the search route and the query route), are the wrong way round, were taken on the same side of the
    stack's table rows switch, were indexed with different embedding models (the hits then move for a reason other
    than the switch), or both found no table row (a drop from zero cannot show); 1 when the after run is lower in
    table hits, else 0. Points and calls are printed, never judged: they move between two real runs."""
    if before["mode"] != after["mode"] or before["table_total"] != after["table_total"]:
        return 2, [
            f"not comparable: {before['mode']} over {before['table_total']} questions against "
            f"{after['mode']} over {after['table_total']}"
        ]
    if before.get("label") == "after" and after.get("label") == "before":
        return 2, ["the runs are the wrong way round: name the before run first"]
    if before.get("table_rows") is not None and before.get("table_rows") == after.get("table_rows"):
        return 2, [
            "not comparable: both runs report the stack's table rows switch the same way; was kb-service restarted?"
        ]
    if before.get("embedder") != after.get("embedder"):
        return 2, [
            f"not comparable: the runs were indexed with different embedding models "
            f"({before.get('embedder') or 'unknown'} and {after.get('embedder') or 'unknown'})"
        ]
    lines = [_describe("before", before), _describe("after", after)]
    low, high = _hits(before), _hits(after)
    if low == 0 and high == 0:
        return 2, [*lines, "NOT MEASURABLE: neither run found a table row, so the compare cannot show a drop"]
    if before.get("embedder") == "none":
        # The decision to turn Table rows on is about a stack with meaning search; this pass says nothing about it.
        lines.append(
            "keyword search only: no embedding model ran, so this does not clear the switch for a stack with one"
        )
    if high < low:
        return 1, [*lines, f"FAILED: table hits fell from {low:g} to {high:g} of {before['table_total']}"]
    return 0, [*lines, f"passed: table hits {low:g} before and {high:g} after, of {before['table_total']}"]


def compare_files(before: Path, after: Path) -> int:
    runs: list[dict[str, Any]] = []
    for path in (before, after):
        if not path.is_file():
            print(f"no result file {path}")
            return 2
        runs.append(json.loads(path.read_text()))
    code, lines = compare(runs[0], runs[1])
    print("\n".join(lines))
    return code
