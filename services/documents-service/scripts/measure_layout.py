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
from collections.abc import Generator
from typing import Any, cast

import httpx
import layout_models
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


def _definitions(truth: Json, definitions: list[Json], *, units: bool = True) -> list[Json]:
    """The kind's fields as the layout pipeline takes them: `field` for the key, a datasheet value's printed unit, and
    the court order's struck-text field allowed to cite struck words (its job is to name them). The unit comes from the
    answer key, so a real run (`units=False`) leaves it out and sends what the current pipeline gets."""
    out: list[Json] = []
    for d in definitions:
        f = {**d, "field": d["key"]}
        want = next((t for t in truth["fields"] if t["field"] == d["key"]), None)
        if units and truth["id"] == "datasheet" and d["key"].endswith("_value") and want and " " in str(want["value"]):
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


def layout_document(pages: list[Page], defs: list[Json], vision: Any, language: Any, texts: dict[int, str]) -> Json:
    """One document through the layout pipeline, as documents-service returns an extraction. A model that refused or
    answered nothing readable fails the document, so its fields score unread rather than missed."""
    try:
        out = pipeline.run(pages, defs, vision, language, floor=FLOOR)
    except layout_models.Failed as e:
        return {"status": "failed", "path": "layout", "error": {"code": "model_failed", "message": str(e)}}
    fields = {d["key"]: _service_shaped(d, out.fields[d["key"]], texts, pages) for d in defs}
    return {"status": "done", "path": "layout", "fields": fields, "problems": [p["check"] for p in out.problems]}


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
        extraction = layout_document(read, defs, vision, ScriptedLanguage(truth, answers), texts)
        seen["visionCalls"] += vision.asked
        flagged = [f"{r.kind} p{r.page}" for page in read for r in page.regions]
        if flagged and truth["id"] not in EXPECTED_TABLES:
            seen.setdefault("setRegions", {})[truth["id"]] = flagged
        if truth["id"] in EXPECTED_TABLES:
            seen["pages"][truth["id"]] = {
                "tables": docling_tables, "expectedTables": EXPECTED_TABLES[truth["id"]],
                "regions": sorted(r.kind for r in read[0].regions),
                "problems": extraction["problems"],
            }  # fmt: skip
        extractions[truth["id"]] = extraction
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


# ── the real run: both pipelines on real models, under one budget ──

STEPS = ("layout-map", "layout-look")
# Refusals that come from how the stack is set up, not from a document: every later call would meet the same one, so
# the run stops at the first rather than spending the set's reads on calls that cannot answer.
SET_UP = ("provider_key_missing", "provider_auth_failed", "model_unavailable", "shared_model_unavailable",
          "images_not_cleared", "alias_not_found", "price_required", "sensitivity_not_cleared")  # fmt: skip


def _set_up_fault(error: Any) -> str | None:
    """The set-up refusal an error names, if any: a current-pipeline error body or a layout failure message."""
    text = repr(error) if error else ""
    return next((code for code in SET_UP if code in text), None)


def _window(models: Any, since: str) -> list[Json]:
    """Every extract-alias call logged since `since`, another session's included, so the stop is never late."""
    out: list[Json] = []
    page = 1
    while True:
        r = models.get("/v1/models/calls", params={"alias": "extract", "pageSize": 100, "page": page})
        r.raise_for_status()
        body = r.json()["data"]
        rows = [c for c in body["data"] if c["createdAt"] >= since]
        out += rows
        if len(rows) < len(body["data"]) or not body["pagination"]["hasNext"]:
            return out
        page += 1


def _cost(rows: list[Json]) -> float:
    return sum(float(mes.Decimal(str(c.get("cost") or "0"))) for c in rows)


def _spend(rows: list[Json]) -> Json:
    return {"calls": len(rows), "costUsd": round(_cost(rows), 6),
            "inputTokens": sum(int(c.get("inputTokens") or 0) for c in rows),
            "outputTokens": sum(int(c.get("outputTokens") or 0) for c in rows),
            "models": sorted({str(c.get("providerModel")) for c in rows}),
            "outcomes": sorted({str(c.get("outcome")) for c in rows})}  # fmt: skip


def _layout_worst(meter: Any, read: list[Page]) -> float:
    words = [w for p in read for w in p.words]
    language = meter.worst(layout_models.PROMPT_TOKENS + sum(len(w.text) + 40 for w in words) // 4)
    image = meter.worst(layout_models.PROMPT_TOKENS + layout_models.IMAGE_TOKENS + len(words) * 4)
    return language + image * sum(len(p.regions) for p in read)


def real_side_by_side(a: Any) -> int:
    import asyncio  # noqa: PLC0415
    import json  # noqa: PLC0415
    import os  # noqa: PLC0415
    from datetime import UTC, datetime  # noqa: PLC0415

    from ops_service_kit.model_calls import ModelCalls  # noqa: PLC0415

    api = mes._module("api_as", mes.ROOT / "scripts" / "api_as.py")
    loan = mes.loan
    urls = api.addresses("local")
    session = api.token("local", a.role, urls)
    headers = {"X-Team-Id": str(session.get("team") or "")}
    watcher = api.token("local", a.model_role, urls)
    model_headers = {"X-Team-Id": str(watcher.get("team") or "")}
    # The run outlasts a session, so each client signs in again when its token is refused.
    auth, model_auth = Signed(api, urls, a.role), Signed(api, urls, a.model_role)
    me = httpx.get(f"{urls['platform']}/v1/me", headers=headers, auth=auth, timeout=30)
    tenant = str(loan._data(me)["tenantId"])
    built, pages = gen.build_set(), look.build_pages()
    definitions = {k: spec["fields"] for k, spec in gen.KINDS.items()} | {p.truth["id"]: p.definitions for p in pages}
    docs = [(d.truth, d.data) for d in built.documents] + [(p.truth, p.data) for p in pages]
    with httpx.Client(base_url=urls["models"], headers=model_headers, auth=model_auth, timeout=30) as models:
        model = loan.model_in_use(models)
        before = mes._alias_row(models)
    print(f"model: {model['line']}")
    if model["fake"] and not a.allow_fake:
        print("docs-baseline: stopped before any read; a fake model's answers measure nothing (--allow-fake runs it)")
        return 3
    price = mes._price(before)
    if price is None:
        print("docs-baseline: stopped before any read; the alias has no price")
        return 2

    # Docling reads every file first: it is free, and a crash here costs nothing.
    reader = Reader()
    read: dict[str, list[Page]] = {}
    read_seconds: dict[str, float] = {}
    for truth, data in docs:
        started = time.perf_counter()
        read[truth["id"]] = reader.read(data, f"{truth['id']}{gen.extension(truth)}")
        read_seconds[truth["id"]] = time.perf_counter() - started
    print(f"read: {len(read)} files with Docling in {sum(read_seconds.values()):.0f}s")

    meter = layout_models.Meter(lambda: 0.0, a.budget_usd, price)
    current_worst = mes.worst_case_usd(built.documents, pages, price=price) or a.budget_usd
    layout_worst = sum(_layout_worst(meter, r) for r in read.values())
    print(f"budget: at most ${current_worst:.2f} current + ${layout_worst:.2f} layout of ${a.budget_usd:g}")
    if current_worst + layout_worst > a.budget_usd:
        print("docs-baseline: stopped before any call; both runs together could pass the budget")
        return 2

    since = datetime.now(UTC).isoformat()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_dir = mes.OUT / f"{stamp}-layout"
    out_dir.mkdir(parents=True, exist_ok=True)
    per_doc: dict[str, dict[str, Json]] = {"current": {}, "layout": {}}
    stopped: str | None = None
    readings: dict[str, Json] = {}
    layout_readings: dict[str, Json] = {}
    current: dict[str, Json] = {}
    layout: dict[str, Json] = {}
    with (
        httpx.Client(base_url=urls["files"], headers=headers, auth=auth, timeout=300) as files,
        httpx.Client(base_url=urls["documents"], headers=headers, auth=auth, timeout=600) as documents,
        httpx.Client(base_url=urls["models"], headers=model_headers, auth=model_auth, timeout=30) as models,
    ):
        spent = [0.0]

        def so_far() -> float:
            spent[0] = _cost(_window(models, since))
            return spent[0]

        meter.spent = so_far
        # The current pipeline, through the stack, one document at a time under the same stop.
        for truth, data in docs:
            worst = mes.worst_case_usd([SimpleDoc(truth, data)], [], price=price) or a.budget_usd
            if so_far() + worst > a.budget_usd:
                stopped = f"current stopped before {truth['id']}: ${spent[0]:.4f} spent, worst case ${worst:.4f}"
                break
            n, started = len(_window(models, since)), time.perf_counter()
            readings[truth["id"]], current[truth["id"]] = mes._read_one(
                (files, documents), truth, data, definitions[truth["type"]], a.timeout
            )
            rows = _window(models, since)
            rows = [r for r in rows if r.get("stepId") not in STEPS][: len(rows) - n]
            per_doc["current"][truth["id"]] = {"seconds": time.perf_counter() - started, "calls": len(rows),
                                               "costUsd": _cost(rows)}  # fmt: skip
            got = current[truth["id"]]
            print(
                f"current {truth['id']}: {got.get('status')} {per_doc['current'][truth['id']]} {got.get('error') or ''}"
            )
            if fault := _set_up_fault(got.get("error")):
                stopped = f"current stopped at {truth['id']}: {fault}, a set-up refusal every call would meet"
                break
        between = datetime.now(UTC).isoformat()

        # The layout pipeline: the pages Docling read, the models through ModelCalls on the extract alias.
        loop = asyncio.new_event_loop()
        key = os.environ.get("LAYOUT_MODELS_KEY", "mk_dev_extract")
        http = httpx.AsyncClient(base_url=urls["models"], timeout=300)
        caller = layout_models.Caller(ModelCalls(http, key, loan.EXTRACT_ALIAS), meter, tenant, loop)
        for truth, data in docs if stopped is None else []:
            ident = truth["id"]
            # The text the layout pipeline read is Docling's words, so its quotes are checked against that.
            texts = {p.number: " ".join(w.text for w in p.words) for p in read[ident]}
            layout_readings[ident] = reading_of(texts)
            defs = _definitions(truth, definitions[truth["type"]], units=False)
            vision = layout_models.RealVision(caller, ident, data, mes.MIME[truth["format"]])
            calls, started = meter.calls, time.perf_counter()
            try:
                layout[ident] = layout_document(read[ident], defs, vision,
                                                layout_models.RealLanguage(caller, ident), texts)  # fmt: skip
            except layout_models.Stopped as e:
                stopped = f"layout {e}"
                break
            for name, png in vision.crops.items():
                (out_dir / f"{name}.png").write_bytes(png)
            per_doc["layout"][ident] = {"seconds": read_seconds[ident] + time.perf_counter() - started,
                                        "calls": meter.calls - calls}  # fmt: skip
            got = layout[ident]
            print(f"layout {ident}: {got['status']} {per_doc['layout'][ident]} {got.get('error') or ''}")
            if fault := _set_up_fault(got.get("error")):
                stopped = f"layout stopped at {ident}: {fault}, a set-up refusal every call would meet"
                break
        loop.run_until_complete(http.aclose())
        loop.close()
        rows_current = _window(models, since)
        rows_layout = [r for r in rows_current if r["createdAt"] >= between and r.get("stepId") in STEPS]
        rows_current = [r for r in rows_current if r.get("stepId") not in STEPS]
        after = mes._alias_row(models)

    # Layout per-document cost from the call log, by the order its calls were sent.
    ordered = sorted(rows_layout, key=lambda r: r["createdAt"])
    i = 0
    for d in per_doc["layout"].values():
        d["costUsd"] = _cost(ordered[i : i + d["calls"]])
        i += d["calls"]
    provenance = {
        "current": _spend(rows_current),
        "layout": _spend(rows_layout),
        "layoutCallsSent": meter.calls,
        "aliasUnchanged": all(before.get(k) == after.get(k) for k in ("modelId", "version")),
        "model": before.get("modelId"),
    }  # fmt: skip
    truths = [t for t, _ in docs]
    real = {
        name: mes._result(Run(truths, definitions, seen, got), pages, built.seed, model | {"pipeline": name})
        for name, seen, got in (("current", readings, current), ("layout", layout_readings, layout))
    }  # fmt: skip
    scripted = {"current": scripted_run(), "layout": layout_run(reader)[0]}
    diffs = {name: _differs(real[name], scripted[name]) for name in real}
    result = {"measuredAt": stamp, "model": model, "provenance": provenance, "perDocument": per_doc,
              "stopped": stopped, "scriptedDiffers": {k: len(v) for k, v in diffs.items()},
              "disagree": _disagree(real["current"], real["layout"]), "current": real["current"],
              "layout": real["layout"]}  # fmt: skip
    (out_dir / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(real_report(result, truths))
    print(f"\nresult: {out_dir / 'result.json'} (crops beside it)")
    if not provenance["aliasUnchanged"]:
        return 5
    # A run whose every call failed measured nothing, whatever the table shows.
    outcomes = {
        str(o) for side in ("current", "layout") for o in cast(list[Any], cast(Json, provenance[side])["outcomes"])
    }
    return 6 if stopped or outcomes <= {"error", "denied"} else 0


class Signed(httpx.Auth):
    """A role's bearer token on every request, signed in again once when a request is refused with 401."""

    def __init__(self, api: Any, urls: dict[str, str], role: str) -> None:
        self.api, self.urls, self.role = api, urls, role
        self.token = str(api.token("local", role, urls)["token"])

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        request.headers["Authorization"] = f"Bearer {self.token}"
        response = yield request
        if response.status_code == 401:
            self.token = str(self.api.token("local", self.role, self.urls, fresh=True)["token"])
            request.headers["Authorization"] = f"Bearer {self.token}"
            yield request


class SimpleDoc:
    """A document as worst_case_usd takes one."""

    def __init__(self, truth: Json, data: bytes) -> None:
        self.truth, self.data = truth, data


def _statuses(result: Json) -> dict[tuple[str, str], Json]:
    return {(r["document"], r["field"]): r for r in result["fields"]}


def _differs(real: Json, scripted: Json) -> list[tuple[str, str]]:
    a, b = _statuses(real), _statuses(scripted)
    return [k for k in a if k in b and a[k]["status"] != b[k]["status"]]


def _disagree(current: Json, layout: Json) -> list[Json]:
    a, b = _statuses(current), _statuses(layout)
    return [{"document": k[0], "field": k[1], "expected": a[k]["expected"],
             "current": [a[k]["status"], a[k].get("got")], "layout": [b[k]["status"], b[k].get("got")]}
            for k in a if k in b and a[k]["status"] != b[k]["status"]]  # fmt: skip


def real_report(result: Json, truths: list[Json]) -> str:
    kind_of = {t["id"]: t["type"] for t in truths}
    pages_of = {t["id"]: t["pages"] for t in truths}

    def money(name: str, kind: str) -> str:
        docs = {i: d for i, d in result["perDocument"][name].items() if kind_of[i] == kind}
        n = sum(pages_of[i] for i in docs) or 1
        calls, cost = sum(d["calls"] for d in docs.values()), sum(d.get("costUsd", 0) for d in docs.values())
        return f"{calls:>3} calls ${cost:.4f} {sum(d['seconds'] for d in docs.values()) / n:5.1f}s/p"

    cur, lay = result["current"], result["layout"]
    lines = [f"{'':<20} {'current':<54} {'layout':<54}"]
    for kind in [*cur["byKind"], *cur.get("lookAlike", {})]:
        a = cur["byKind"].get(kind) or cur["lookAlike"].get(kind)
        b = lay["byKind"].get(kind) or lay["lookAlike"].get(kind)
        if a and b:
            lines.append(f"  {kind:<18} {_cell(a)} {money('current', kind):<30} {_cell(b)} {money('layout', kind)}")
    lines.append(f"  {'set total':<18} {_cell(cur['total'])} {'':<30} {_cell(lay['total'])}")
    p = result["provenance"]
    for name in ("current", "layout"):
        s = p[name]
        lines.append(f"{name}: {s['calls']} calls, ${s['costUsd']:.4f}, models {s['models']}, outcomes {s['outcomes']}")
    lines += [
        f"provenance: layout sent {p['layoutCallsSent']} calls, call log holds {p['layout']['calls']}; "
        f"alias unchanged {p['aliasUnchanged']}",
        f"outcomes that differ from the scripted run: {result['scriptedDiffers']}",
        f"stopped: {result['stopped']}" if result["stopped"] else "stopped: no",
        f"fields where the pipelines disagree: {len(result['disagree'])}",
    ]
    lines += [f"  {d['document']}.{d['field']}: want {d['expected']!r}; current {d['current']}; layout {d['layout']}"
              for d in result["disagree"]]  # fmt: skip
    return "\n".join(lines)
