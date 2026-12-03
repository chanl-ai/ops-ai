"""The layout-first pipeline on the short set and the look-alike pages, beside the current pipeline
(`make docs-baseline PIPELINE=layout SCRIPTED=1`).

Both pipelines answer from the same scripted model with the same planted mistakes (measure_extraction_set.SCRIPT), so
the side-by-side is a WIRING CHECK: it shows each pipeline's guards catching the planted mistakes, what the local
reader (Docling) found on each page, and its seconds per page. It is not accuracy; a real-model comparison needs a run
with real models.

The scripted language model answers word ids: for each field it looks up the scripted value among the reader's words
(consecutive words that spell it, skipping struck words; else each of its words on its own). A value the reader never
produced as words comes back with no ids, so the reader's misses show as missing fields. The scripted vision model
answers each flagged region from the truth: chart series by their printed names, the handwritten value, and the
struck words under a strike line."""

from __future__ import annotations

import copy
import time
from typing import Any, cast

import measure_extraction_set
from measure_extraction_set import SCRIPT, Json, Run, reading_of, scripted_run

from ops_documents.layout import pipeline, tables
from ops_documents.layout.checks import number as cell_number
from ops_documents.layout.reader import Reader
from ops_documents.layout.words import Page, Region
from ops_extract import checks
from ops_extract.checks import fold
from ops_extract.shapes import FieldDefinition

# The set's own scoring helpers, shared rather than copied; untyped like its other sibling scripts.
mes: Any = measure_extraction_set
gen = mes._module("make_extraction_set")
look = mes._module("make_look_alike_pages")
FLOOR = 0.6
EXPECTED_TABLES = {"annual_report": 2, "datasheet": 1, "research_chart": 0, "court_order": 0}
# A reader-side plant: one annual-report row loses all its values, as a table reader can drop a row's numbers. The
# pipeline must fail that statement's column sums, not cut the row out as a section title.
LOST_ROW_PAGE = "annual_report"


def lost_row(page: Page, truth: Json) -> Json:
    """Empty the value cells of the first data row (after the header row, a number in every value cell) of the page's
    first table, run the pipeline on that page alone, and say whether a column sum failed naming the row."""
    table, header = page.tables[0], None
    for r, row in enumerate(table.grid):
        label, values = tables.text_of(row[0], page) if row else None, [tables.text_of(c, page) for c in row[1:]]
        if not any(values):
            continue
        if header is None:
            header = r  # the column headers (years), not a data row
            continue
        numbers = all(v and cell_number(v) is not None for v in values)
        if label and numbers and not label.lower().startswith("total"):
            table.grid[r] = [row[0], *([] for _ in row[1:])]
            break
    else:
        return {"row": None, "caught": False, "problems": []}
    out = pipeline.run([page], [], ScriptedVision(truth), ScriptedLanguage(truth, {}), floor=FLOOR)
    sums = [p["check"] for p in out.problems if p["check"].startswith("sum:") and label in p["why"]]
    return {"row": label, "caught": bool(sums), "problems": sums}


def _inside(box: Any, region: Region) -> bool:
    cx, cy = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2
    return region.box.x0 <= cx <= region.box.x1 and region.box.y0 <= cy <= region.box.y1


class ScriptedVision:
    def __init__(self, truth: Json) -> None:
        self.truth = truth
        self.asked = 0

    def look(self, region: Region, page: Page) -> dict[str, Any]:
        self.asked += 1
        if region.kind == "struck":
            return {"struck": [w.id for w in page.words if _inside(w.box, region)]}
        if region.kind == "handwriting":
            hand = next((f for f in self.truth["fields"] if f.get("handwritten")), None)
            return {"text": hand["value"], "confidence": 0.9} if hand else {}
        return self._chart(page)

    def _chart(self, page: Page) -> dict[str, Any]:
        """Series by their printed legend names, read from the truth's share_<series>_<year> fields."""
        values: dict[str, dict[str, str]] = {}
        for f in self.truth["fields"]:
            slug, _, year = f["field"].removeprefix("share_").rpartition("_")
            values.setdefault(slug, {})[year] = f["value"]
        words = [w.text for w in page.words]
        names = {look._slug(" ".join(words[i:j])): " ".join(words[i:j])
                 for i in range(len(words)) for j in range(i + 1, min(i + 5, len(words)) + 1)}  # fmt: skip
        years = sorted({y for v in values.values() for y in v})
        series = [{"name": names.get(slug, ""), "values": [v.get(y, "") for y in years]} for slug, v in values.items()]
        return {"columns": years, "series": series}


class ScriptedLanguage:
    def __init__(self, truth: Json, answers: dict[str, Json]) -> None:
        self.truth, self.answers = truth, answers

    def map(self, definitions: list[dict[str, Any]], words: list[dict[str, Any]]) -> dict[str, list[str]]:
        return {d["field"]: self._ids(d, words) for d in definitions}

    def _ids(self, definition: dict[str, Any], words: list[dict[str, Any]]) -> list[str]:
        said = self.answers.get(definition["field"]) or {}
        if said.get("value") is None:
            return []
        want = [fold(t).rstrip(",") for t in str(said["value"]).split() if fold(t).rstrip(",")]
        # A planted "read the struck value as current" cites the struck word, as a careless model would.
        planted = SCRIPT.get((self.truth["id"], definition["field"])) or {}
        wants_struck = bool(definition.get("readsStruck")) or bool(planted.get("struck"))
        pool = [w for w in words if wants_struck or not w["struck"]]
        texts = [fold(w["text"]).rstrip(",") for w in pool]
        for i in range(len(pool) - len(want) + 1):
            if texts[i : i + len(want)] == want:
                return [w["id"] for w in pool[i : i + len(want)]]

        # A number held inside a word ("****1380" for a last four); any other word must match whole.
        def holds(t: str, x: str) -> bool:
            return t == x or (t.isdigit() and t in x)

        return [next(pool[i]["id"] for i, x in enumerate(texts) if holds(t, x)) for t in want
                if any(holds(t, x) for x in texts)]  # fmt: skip


def _definitions(truth: Json, definitions: list[Json]) -> list[Json]:
    """The kind's fields as the layout pipeline takes them: `field` for the key, a datasheet value's printed unit, and
    the court order's struck-text field allowed to cite struck words (its job is to name them)."""
    out: list[Json] = []
    for d in definitions:
        f = {**d, "field": d["key"]}
        want = next((t for t in truth["fields"] if t["field"] == d["key"]), None)
        if truth["id"] == "datasheet" and d["key"].endswith("_value") and want and " " in str(want["value"]):
            f["unit"] = str(want["value"]).split()[-1]
        if d["key"] == "struck_text":
            f["readsStruck"] = True
        out.append(f)
    return out


def _service_shaped(definition: Json, got: Json, texts: dict[int, str], pages: list[Page]) -> Json:
    """The layout answer as documents-service returns a field, through the same checks.score, with the layout's own
    refusals and review marks kept."""
    by_id = {w.id: w for p in pages for w in p.words}
    page = by_id[got["sources"][0]].page if got.get("sources") and got["sources"][0] in by_id else None
    if got.get("rejected"):
        return {"value": None, "extractedValue": got.get("quote"), "needsReview": True, "rejected": got["rejected"],
                "citation": {"page": page}}  # fmt: skip
    answer = None if got.get("value") is None else {"value": got["value"], "page": page, "quote": got["quote"]}
    scored = checks.score(cast(FieldDefinition, definition), answer, texts, set(), file_id="layout", schema_below=None,
                          floor=FLOOR)  # fmt: skip
    scored["needsReview"] = bool(scored.get("needsReview")) or bool(got.get("needsReview"))
    return scored


def layout_run(reader: Reader) -> tuple[Json, Json]:
    """The set and the look-alike pages through the layout pipeline on the scripted models, and what the reader saw."""
    built, pages = gen.build_set(), look.build_pages()
    definitions = {k: spec["fields"] for k, spec in gen.KINDS.items()} | {p.truth["id"]: p.definitions for p in pages}
    docs = [(d.truth, d.source) for d in built.documents] + [(p.truth, p.data) for p in pages]
    readings: dict[str, Json] = {}
    extractions: dict[str, Json] = {}
    seen: Json = {"seconds": [], "visionCalls": 0, "pages": {}}
    for truth, source in docs:
        texts = mes._texts(source, truth["format"], truth["id"])
        readings[truth["id"]] = reading_of(texts)
        read = reader.read(source, f"{truth['id']}.{truth['format']}")
        seen["seconds"] += [p.seconds for p in read]
        docling_tables = read[0].source_tables
        # The same planted stop as the current pipeline's: a read that never reached the later pages.
        if (stop := mes.READ_PAGES.get(truth["id"])) is not None:
            read = read[:stop]
        defs = _definitions(truth, definitions[truth["type"]])
        answers = {f["field"]: mes._scripted_answer(truth, f, SCRIPT) for f in truth["fields"]}
        if truth["id"] == LOST_ROW_PAGE and read and read[0].tables:
            seen["lostRow"] = lost_row(copy.deepcopy(read[0]), truth)
        vision = ScriptedVision(truth)
        out = pipeline.run(read, defs, vision, ScriptedLanguage(truth, answers), floor=FLOOR)
        seen["visionCalls"] += vision.asked
        flagged = [f"{r.kind} p{r.page}" for page in read for r in page.regions]
        if flagged and truth["id"] not in EXPECTED_TABLES:
            seen.setdefault("setRegions", {})[truth["id"]] = flagged
        if truth["id"] in EXPECTED_TABLES:
            seen["pages"][truth["id"]] = {
                "tables": docling_tables, "expectedTables": EXPECTED_TABLES[truth["id"]],
                "regions": sorted(r.kind for r in read[0].regions),
                "problems": [p["check"] for p in out.problems],
            }  # fmt: skip
        fields = {d["key"]: _service_shaped(d, out.fields[d["key"]], texts, read) for d in defs}
        extractions[truth["id"]] = {"status": "done", "path": "layout", "fields": fields}
        if stop is not None:
            extractions[truth["id"]]["readPages"] = stop
    model = {"fake": True, "scripted": True, "line": "layout pipeline, scripted vision and language models"}
    result = mes._result(Run([t for t, _ in docs], definitions, readings, extractions), pages, built.seed, model)
    return result, seen


def side_by_side(reader: Reader | None = None) -> str:
    started = time.perf_counter()
    current = scripted_run()
    current_seconds = (time.perf_counter() - started) / max(1, sum(t["pages"] for t in _truths()))
    loading = time.perf_counter()
    reader = reader or Reader()
    load_seconds = time.perf_counter() - loading
    layout, seen = layout_run(reader)
    seen["loadSeconds"] = load_seconds
    return report(current, layout, seen, current_seconds)


def _truths() -> list[Json]:
    return [d.truth for d in gen.build_set().documents] + [p.truth for p in look.build_pages()]


def _cell(c: Json) -> str:
    return f"{c['correct']:>3}/{c['total']:<3} w{c['wrong']} m{c['missing']} r{c['rejected']} u{c['unread']}"


def report(current: Json, layout: Json, seen: Json, current_seconds: float) -> str:
    seconds = seen["seconds"]
    lines = [
        "WIRING CHECK, not accuracy: both pipelines answer from the same scripted model with the same planted",
        "mistakes, so these counts show each pipeline's guards, not how well a real model reads. A real-model",
        "comparison is a separate run.",
        "",
        f"{'':<22} {'current':<24} {'layout':<24}",
    ]
    for kind in current["byKind"]:
        if kind in current.get("lookAlike", {}):
            continue
        lines.append(f"  {kind:<20} {_cell(current['byKind'][kind]):<24} {_cell(layout['byKind'][kind]):<24}")
    lines.append(f"  {'set total':<20} {_cell(current['total']):<24} {_cell(layout['total']):<24}")
    lines += ["", "look-alike pages (fields, then the page's own checks passed):"]
    for page in current["lookAlike"]:

        def passed(r: Json, p: str = page) -> str:
            got = [c for c in r["checks"] if c["page"] == p]
            return f"checks {sum(1 for c in got if c['ok'])}/{len(got)}"

        lines.append(f"  {page:<20} {_cell(current['lookAlike'][page]) + ' ' + passed(current):<36} "
                     f"{_cell(layout['lookAlike'][page]) + ' ' + passed(layout)}")  # fmt: skip
    lines += [
        "",
        "cost per page: $0 both (scripted models); a real run prices the language model's words in and ids out,",
        f"plus one vision call per flagged region ({seen['visionCalls']} regions in this set).",
        f"seconds per page: current {current_seconds:.2f} (text layer only); layout {sum(seconds) / len(seconds):.2f} "
        f"mean, {max(seconds):.1f} slowest (Docling on CPU), after {seen['loadSeconds']:.1f}s loading its models once",
        "",
        "what the reader found on the look-alike pages:",
    ]
    for page, s in seen["pages"].items():
        merged = (
            " (read as one, split at section titles)"
            if s["tables"] < s["expectedTables"] and any(p.startswith("tables_merged") for p in s["problems"])
            else ""
        )
        kinds = ", ".join(s["regions"]) or "none"
        note = f"Docling tables {s['tables']} of {s['expectedTables']}{merged}, regions {kinds}"
        if s["problems"]:
            note += f", problems {', '.join(s['problems'])}"
        lines.append(f"  {page:<20} {note}")
    if lost := seen.get("lostRow"):
        verdict = f"caught ({', '.join(lost['problems'])})" if lost["caught"] else "MISSED (no column sum failed)"
        lines.append(f"  planted: {LOST_ROW_PAGE} row {lost['row']!r} lost all its values: {verdict}")
    for ident, flagged in seen.get("setRegions", {}).items():
        lines.append(f"  {ident:<20} (standard set) regions {', '.join(flagged)}")
    return "\n".join(lines)
