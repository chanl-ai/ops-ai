"""Measures extraction on the short-document set and the look-alike pages, per kind and field (`make docs-baseline`).

    uv run python services/documents-service/scripts/measure_extraction_set.py --budget-usd 10 [--as admin]
    uv run python services/documents-service/scripts/measure_extraction_set.py --scripted

A real run refuses to start without `--budget-usd` (at most MAX_BUDGET_USD). It reads the `extract` alias's model and
price, works out the most the run can cost (every document at the reader's output cap, each asked twice), and stops
before any upload when that is over the budget or the price is unknown. Then, per document: one upload, one reading,
one extraction with the kind's fields sent inline (never a document type, which would bring its templates), all
through the public API as the signed-in person. Any extraction answered by a template fails the run, and so does an
alias whose version changed between the reads before and after: the answer does not name its model.

Each expected field is one of:

    correct   the value matches (`document_types.matches`) and its cited page, when it names one, is in the document
    wrong     a value that does not match, or a matching value cited from a page the document does not have (says why)
    missing   no value, though the field's page was read
    rejected  a value the field's own rules refused (the service returns no value and names the rule)
    unread    the field's page never reached the model (`measure_loan_packet.page_read`), or the extraction failed

`citedExact` counts correct values cited on the page the truth names; it is tracked, not gated. The report prints the
model line, a table per kind, the kinds side by side, the overall as a micro total and as the average across kinds,
then the look-alike pages with their own checks (`make_look_alike_pages.check`). JSON goes to
.logs/extraction-set/<time>.json.

`--scripted` runs the same scoring with no network: a scripted model answers from the truth with a few planted
mistakes, and each answer goes through the service's own field checks (`ops_extract.checks.score`), so its table shows
what each status looks like."""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pdfplumber

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE.parent / "src"))

from ops_documents.document_types import dated, matches  # noqa: E402
from ops_extract import checks  # noqa: E402
from ops_extract.shapes import FieldDefinition  # noqa: E402


def _module(name: str, path: Path | None = None) -> Any:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path or HERE / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


loan = _module("measure_loan_packet")
gen = _module("make_extraction_set")
look = _module("make_look_alike_pages")

Json = dict[str, Any]
STATUSES = ("correct", "wrong", "missing", "rejected", "unread")
MAX_BUDGET_USD = 10.0
# The most one extraction may write (Settings.extract_output_tokens' default) and the asks it may take (one re-ask).
OUTPUT_CAP = 8000
ASKS = 2
# Input per call: the prompt and field list, plus each page as text (about 4 characters a token) or as an image.
PROMPT_TOKENS = 3000
IMAGE_PAGE_TOKENS = 2000
MIME = {"pdf": "application/pdf", "png": "image/png",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}  # fmt: skip
OUT = ROOT / ".logs" / "extraction-set"


# ── a scripted model, through the service's own field checks (no network) ──


def reading_of(texts: dict[int, str]) -> Json:
    """A finished reading holding each page's text, as documents-service answers one."""
    return {"status": "done", "pages": [{"number": n, "text": t} for n, t in sorted(texts.items())]}


def scripted_extraction(
    texts: dict[int, str], definitions: list[Json], answers: dict[str, Json], *, read_pages: int | None = None
) -> Json:
    """The extraction documents-service returns for these answers ({key: {value, page, quote?}}): each field scored by
    `ops_extract.checks.score`, which cleans, normalises and refuses values as a real read does."""
    sent = {n: t for n, t in texts.items() if read_pages is None or n <= read_pages}
    fields: Json = {}
    for f in definitions:
        said = answers.get(f["key"])
        if said is not None and said.get("value") is not None and "quote" not in said:
            said = {**said, "quote": str(said["value"])}
        fields[f["key"]] = checks.score(
            cast(FieldDefinition, f), said, sent, set(), file_id="scripted", schema_below=None, floor=0.6
        )
    out: Json = {"status": "done", "path": "model", "fields": fields}
    if read_pages is not None:
        out["readPages"] = read_pages
    return out


# ── scoring ──


def score_field(definition: Json, want: Json, pages: int, got: Json | None, *, read: bool) -> Json:
    """One expected field: the loan packet's rule (an unread page is never correct; a page outside the document is
    wrong with a reason), with a refused value counted as rejected rather than missing."""
    row = loan.score_field(definition, want, (1, pages), got, read=read, matches=matches)
    if read and got and got.get("rejected"):
        row = {**row, "status": "rejected", "got": got.get("extractedValue"), "why": str(got["rejected"])}
    row["citedExact"] = row["status"] == "correct" and row.get("citedPage") == want["page"]
    return row


def score_document(
    truth: Json, definitions: list[Json], reading: Json, extraction: Json, _matches: Any = None
) -> list[Json]:
    fields = {f["key"]: f for f in dated(definitions, None)}
    records: list[Json] = loan._records(extraction)
    record: Json = records[0] if records else {}
    rows: list[Json] = []
    for want in truth["fields"]:
        definition = fields.get(want["field"], {"key": want["field"], "type": "text"})
        read = loan.page_read(reading, extraction, want["page"])
        got = record.get(want["field"])
        found = cast(Json, got) if isinstance(got, dict) else None
        row = score_field(definition, want, truth["pages"], found, read=read)
        rows.append({"kind": truth["type"], "document": truth["id"], **row})
    return rows


def tally(rows: list[Json]) -> Json:
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in STATUSES}
    total = len(rows)
    exact = sum(1 for r in rows if r.get("citedExact"))
    return {**counts, "total": total, "citedExact": exact,
            "accuracy": round(counts["correct"] / total, 4) if total else 0.0}  # fmt: skip


def score_set(
    truths: list[Json], definitions: dict[str, list[Json]], readings: dict[str, Json], extractions: dict[str, Json]
) -> Json:
    """Every document scored; counts per kind and per field, the micro total and the average across kinds."""
    rows: list[Json] = []
    for t in truths:
        extraction = extractions.get(t["id"]) or {"status": "not run"}
        rows += score_document(t, definitions[t["type"]], readings.get(t["id"]) or {}, extraction)
    kinds = list(dict.fromkeys(t["type"] for t in truths))
    by_kind = {k: tally([r for r in rows if r["kind"] == k]) for k in kinds}
    keys = list(dict.fromkeys((r["kind"], r["field"]) for r in rows))
    by_field = {f"{k}.{f}": tally([r for r in rows if (r["kind"], r["field"]) == (k, f)]) for k, f in keys}
    average = round(sum(c["accuracy"] for c in by_kind.values()) / len(by_kind), 4) if by_kind else 0.0
    return {"total": tally(rows), "averageAcrossKinds": average, "byKind": by_kind, "byField": by_field,
            "fields": rows}  # fmt: skip


def look_alike_checks(pages: Iterable[Any], extractions: dict[str, Json]) -> list[Json]:
    out: list[Json] = []
    for p in pages:
        records = loan._records(extractions.get(p.truth["id"]) or {})
        for c in look.check(p.truth, records[0] if records else {}):
            out.append({"page": p.truth["id"], **c})
    return out


def refuse_template(extractions: dict[str, Json]) -> None:
    """A template answers from its saved positions, so the run would measure the template rather than the model."""
    used = [i for i, e in extractions.items() if e.get("path") == "template"]
    if used:
        raise SystemExit(f"docs-baseline: {', '.join(used)} read by a template; the run measures the model only")


# ── the report ──


def _line(name: str, c: Json, width: int = 34, *, wiring: bool = False) -> str:
    # A scripted model answers from the truth, so its match rate measures the scorer's wiring, never a model; the
    # percentage is left out so it cannot be quoted as accuracy.
    rate = "" if wiring else f" {c['accuracy']:>6.1%}"
    return (f"  {name:<{width}} {c['correct']:>3}/{c['total']:<3}{rate}  wrong {c['wrong']:<2} "
            f"missing {c['missing']:<2} rejected {c['rejected']:<2} unread {c['unread']:<2} "
            f"right page {c['citedExact']}")  # fmt: skip


def report(result: Json) -> str:
    t = result["total"]
    wiring = bool(result["model"].get("scripted"))
    head = [f"model: {result['model']['line']}"]
    if wiring:
        head = [
            "WIRING CHECK, not accuracy: a scripted model answers from the truth with planted mistakes, so these",
            "counts show the scorer flags each planted mistake. The first accuracy figure is a capped real-model run.",
            *head,
        ]
    lines = [*head, f"set: seed {result['seed']}, develop {result['commit']}"]
    if spend := result["model"].get("spend"):
        lines.append(
            f"spend: {spend['calls']} calls, {spend['inputTokens']} input and {spend['outputTokens']} output tokens, "
            f"${spend['costUsd']:.4f} at the alias price; at most {spend['mostCallsPerRead']} calls per read"
        )
    if result["model"].get("stopped"):
        lines.append(f"stopped: {result['model']['stopped']}")
    lines.append("")

    def line(name: str, c: Json) -> str:
        return _line(name, c, wiring=wiring)

    for kind, c in result["byKind"].items():
        if kind in result.get("lookAlike", {}):
            continue
        lines.append(f"{kind}:")
        lines += [line(k.split(".", 1)[1], v) for k, v in result["byField"].items() if k.startswith(f"{kind}.")]
        lines += [line("all fields", c), ""]
    lines.append("kinds:")
    lines += [line(k, c) for k, c in result["byKind"].items() if k not in result.get("lookAlike", {})]
    if wiring:
        lines += ["", f"wiring: {t['correct']}/{t['total']} fields matched the truth; right page {t['citedExact']}"]
    else:
        lines += [
            "",
            f"overall: {t['correct']}/{t['total']} correct ({t['accuracy']:.1%}) micro; "
            f"{result['averageAcrossKinds']:.1%} average across kinds; right page {t['citedExact']}",
        ]
    if result.get("lookAlike"):
        lines += ["", "look-alike pages:"]
        for ident, c in result["lookAlike"].items():
            lines.append(line(ident, c))
            for chk in (x for x in result["checks"] if x["page"] == ident):
                mark = "pass" if chk["ok"] else f"FLAG {chk['why']}"
                if chk.get("expectedFail") and not chk["ok"]:
                    mark += " (expected fail until handwritten values are always reviewed)"
                lines.append(f"    {chk['check']}: {mark}")
    for status in ("wrong", "missing", "rejected", "unread"):
        hits = [r for r in result["fields"] if r["status"] == status]
        if hits:
            lines += ["", f"{status} ({len(hits)}):"]
            for r in hits:
                got = f" got {r['got']!r}" if status in ("wrong", "rejected") else ""
                why = f" ({r['why']})" if r.get("why") else ""
                lines.append(f"  {r['document']}.{r['field']} p{r['page']}: want {r['expected']!r}{got}{why}")
    return "\n".join(lines)


# ── the scripted run ──

# Planted mistakes, one per status the report prints, so the scripted table shows each: (document, field) to what the
# scripted model answers instead of the truth.
SCRIPT: dict[tuple[str, str], Json] = {
    ("invoice-2", "invoice_no"): {"label": "Invoice No: "},
    ("bank_statement-3", "period_end"): {"value": "41/18/2026"},
    ("pay_slip-4", "net_pay"): {"value": None},
    ("id_document-3", "expiry_date"): {"value": "01/01/2001"},
    ("application_form-1", "signed_date"): {"page": 9},
    ("annual_report", "revenue_orchard_tours_2026"): {"value": None},
    # A whole column dropped: every 2025 expenses cell and its total read as nothing.
    **{("annual_report", f"expenses_{look._slug(r)}_2025"): {"value": None} for r in [*look.EXPENSES, "total"]},
    ("datasheet", "quiescent_current_no_load_value"): {"unit": "uA"},
    ("court_order", "case_number"): {"struck": True},
}
READ_PAGES = {"application_form-3": 1}


def _texts(data: bytes, fmt: str, ident: str) -> dict[int, str]:
    if fmt == "docx":
        from ops_ingest.reading.parsed import ParsedFile  # noqa: PLC0415

        parsed = ParsedFile(data, filename=f"{ident}.docx", mime_type=MIME["docx"])
        return {n: parsed.page(n).text for n in range(1, parsed.facts.page_count + 1)}
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return {n: p.extract_text() or "" for n, p in enumerate(pdf.pages, start=1)}


def _scripted_answer(truth: Json, f: Json, script: dict[tuple[str, str], Json]) -> Json:
    said: Json = {"value": f["value"], "page": f["page"]}
    plan = script.get((truth["id"], f["field"]))
    if plan is None:
        return said
    if "label" in plan:
        return {**said, "value": f"{plan['label']}{f['value']}", "quote": f["value"]}
    if plan.get("unit"):
        return {**said, "value": str(f["value"]).replace(look.MICRO + "A", plan["unit"])}
    if plan.get("struck"):
        return {**said, "value": f["struck"]}
    return {**said, **plan}


def scripted_run(
    *,
    only: list[str] | None = None,
    failed: list[str] | None = None,
    script: dict[tuple[str, str], Json] | None = None,
) -> Json:
    """The whole set and the look-alike pages scored on the scripted model's answers. `failed` kinds have every
    extraction fail; `only` limits the documents."""
    plan = SCRIPT if script is None else script
    built = gen.build_set()
    pages = look.build_pages()
    definitions = {k: spec["fields"] for k, spec in gen.KINDS.items()} | {p.truth["id"]: p.definitions for p in pages}
    docs = [(d.truth, d.source) for d in built.documents] + [(p.truth, p.data) for p in pages]
    if only:
        docs = [d for d in docs if d[0]["id"] in only]
    readings: dict[str, Json] = {}
    extractions: dict[str, Json] = {}
    for truth, source in docs:
        texts = _texts(source, truth["format"], truth["id"])
        readings[truth["id"]] = reading_of(texts)
        if truth["type"] in (failed or []):
            extractions[truth["id"]] = {
                "status": "failed",
                "error": {"code": "scripted", "message": "failed on purpose"},
            }
            continue
        answers = {f["field"]: _scripted_answer(truth, f, plan) for f in truth["fields"]}
        extractions[truth["id"]] = scripted_extraction(
            texts, definitions[truth["type"]], answers, read_pages=READ_PAGES.get(truth["id"])
        )
    model = {
        "fake": True,
        "scripted": True,
        "line": "scripted model (no network, answers from the truth with planted mistakes)",
    }
    return _result(Run([t for t, _ in docs], definitions, readings, extractions), pages, built.seed, model)


@dataclass
class Run:
    """What a run read: each document's truth, the kinds' field definitions, and its reading and extraction by id."""

    truths: list[Json]
    definitions: dict[str, list[Json]]
    readings: dict[str, Json]
    extractions: dict[str, Json]


def _result(run: Run, pages: list[Any], seed: int, model: Json) -> Json:
    truths, definitions, readings, extractions = run.truths, run.definitions, run.readings, run.extractions
    set_truths = [t for t in truths if t["type"] in gen.KINDS]
    result = score_set(set_truths, definitions, readings, extractions)
    shown = [p for p in pages if p.truth["id"] in {t["id"] for t in truths}]
    looked = score_set([p.truth for p in shown], definitions, readings, extractions)
    commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                            check=False)  # fmt: skip
    return result | {
        "seed": seed,
        "commit": commit.stdout.strip() or "unknown",
        "model": model,
        "lookAlike": looked["byKind"],
        "checks": look_alike_checks(shown, extractions),
        "fields": result["fields"] + looked["fields"],
        "byField": result["byField"] | looked["byField"],
        "extractions": {
            i: {k: e.get(k) for k in ("id", "status", "path", "readPages", "error")} for i, e in extractions.items()
        },
    }


# ── the budget ──


def _price(row: Json) -> tuple[float, float] | None:
    try:
        return float(Decimal(str(row["inputPerMillion"]))), float(Decimal(str(row["outputPerMillion"])))
    except (KeyError, InvalidOperation, ValueError, TypeError):
        return None


def worst_case_usd(
    documents: Iterable[Any], pages: Iterable[Any], *, price: tuple[float, float] | None
) -> float | None:
    """The most the run can spend: per document, the prompt plus each page (text at about 4 characters a token, or an
    image), and the output cap, each asked ASKS times. None when the price is unknown."""
    if price is None:
        return None
    total = 0.0
    for data, fmt, ident in [(d.data, d.truth["format"], d.truth["id"]) for d in documents] + [
        (p.data, "pdf", p.truth["id"]) for p in pages
    ]:
        if fmt == "png":
            tokens_in = PROMPT_TOKENS + IMAGE_PAGE_TOKENS
        else:
            texts = _texts(data, fmt, ident)
            tokens_in = PROMPT_TOKENS + sum(len(t) // 4 + IMAGE_PAGE_TOKENS for t in texts.values())
        total += ASKS * (tokens_in * price[0] + OUTPUT_CAP * price[1]) / 1_000_000
    return round(total, 4)


def within_budget(worst: float | None, budget: float) -> bool:
    return worst is not None and worst <= budget


# ── the real run ──


def read_within_budget(
    docs: list[tuple[Json, bytes]],
    read: Callable[[Json, bytes], tuple[Json, Json]],
    spent: Callable[[], Json],
    worst_of: Callable[[Json, bytes], float],
    budget: float,
) -> tuple[dict[str, tuple[Json, Json]], str | None]:
    """Reads each document while the spend metered so far plus that document's worst case stays within the budget.
    The key has no cap of its own, so this is the only stop; it never sends a read that could cross it."""
    done: dict[str, tuple[Json, Json]] = {}
    for truth, data in docs:
        so_far = float(spent()["costUsd"])
        worst = worst_of(truth, data)
        if so_far + worst > budget:
            return done, (
                f"stopped before {truth['id']}: ${so_far:.2f} spent, its worst case ${worst:.2f} "
                f"could pass the ${budget:g} budget"
            )
        done[truth["id"]] = read(truth, data)
    return done, None


def calls_since(models: httpx.Client, since: str) -> Json:
    """The extract alias's calls metered since `since` (ISO time), from models-service's call log: count, tokens and
    cost at the alias's price. Every call in the window counts, another session's included, so the stop is never
    late."""
    total: Json = {"calls": 0, "inputTokens": 0, "outputTokens": 0, "costUsd": 0.0, "runs": {}}
    page = 1
    while True:
        r = models.get("/v1/models/calls", params={"alias": "extract", "pageSize": 100, "page": page})
        r.raise_for_status()
        body = r.json()["data"]
        rows = [c for c in body["data"] if c["createdAt"] >= since]
        for c in rows:
            total["calls"] += 1
            total["inputTokens"] += int(c["inputTokens"] or 0)
            total["outputTokens"] += int(c["outputTokens"] or 0)
            total["costUsd"] += float(Decimal(str(c["cost"] or "0")))
            runs = cast(dict[str, int], total["runs"])
            runs[str(c["runId"])] = runs.get(str(c["runId"]), 0) + 1
        if len(rows) < len(body["data"]) or not body["pagination"]["hasNext"]:
            return total
        page += 1


def _alias_row(models: httpx.Client) -> Json:
    for alias in (loan.EXTRACT_ALIAS, "default"):
        rows = loan._rows(models.get("/v1/models/aliases", params={"ids": alias}))
        if rows:
            return rows[0]
    return {}


def upload(files: httpx.Client, name: str, body: bytes, fmt: str) -> str:
    meta = {"name": name, "size": len(body), "mime": MIME[fmt], "purpose": "case_attachment"}
    ticket = loan._data(files.post("/v1/files/uploads", json=meta))
    files.put(ticket["uploadUrl"], headers=ticket.get("headers") or {}, content=body).raise_for_status()
    return str(loan._data(files.post(f"/v1/files/uploads/{ticket['fileId']}/complete"))["file"]["id"])


def _read_one(
    clients: tuple[httpx.Client, httpx.Client], truth: Json, data: bytes, defs: list[Json], timeout: float
) -> tuple[Json, Json]:
    files, documents = clients
    wait: Callable[..., Json] = loan._wait
    data_of: Callable[[httpx.Response], Any] = loan._data
    file_id = upload(files, f"{truth['id']}{gen.extension(truth)}", data, truth["format"])
    data_of(documents.post("/v1/documents/readings", json={"fileId": file_id, "ocr": "auto"}))
    reading = wait(lambda: data_of(documents.get(f"/v1/documents/readings/{file_id}")), ("done", "failed"), timeout,
                   f"{truth['id']} reading")  # fmt: skip
    r = documents.post("/v1/documents/extractions", json={"fileId": file_id, "ocr": True, "fields": defs})
    if r.status_code >= 300:
        return reading, {"status": "failed", "error": {"code": str(r.status_code), "message": r.text[:300]}}
    first = r.json()["data"]
    if first.get("status") in ("done", "failed", "unreadable"):
        return reading, first
    done = wait(lambda: data_of(documents.get(f"/v1/documents/extractions/{first['id']}")),
                ("done", "failed", "unreadable"), timeout, f"{truth['id']} read")  # fmt: skip
    return reading, done


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--budget-usd", type=float, help=f"required for a real run, at most {MAX_BUDGET_USD:g}")
    p.add_argument("--scripted", action="store_true", help="score the scripted model's answers, no network")
    p.add_argument("--as", dest="role", default="admin")
    p.add_argument("--model-as", dest="model_role", default="security", help="who reads the model connections")
    p.add_argument("--allow-fake", action="store_true", help="run on a scripted model on the stack (pipeline only)")
    layout_help = "layout: the layout-first pipeline beside the current one (in .venv-layout, make docs-layout-env)"
    p.add_argument("--pipeline", choices=("current", "layout"), default="current", help=layout_help)
    p.add_argument("--timeout", type=float, default=900)
    p.add_argument("--out", type=Path)
    a = p.parse_args(argv)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    if a.pipeline == "layout":
        if not a.scripted:
            if a.budget_usd is None or not 0 < a.budget_usd <= MAX_BUDGET_USD:
                print(f"docs-baseline: a real run needs BUDGET (US dollars, above 0 and at most {MAX_BUDGET_USD:g})")
                return 2
            return int(_module("measure_layout").real_side_by_side(a))
        print(_module("measure_layout").side_by_side())
        return 0
    if a.scripted:
        result = scripted_run()
    else:
        if a.budget_usd is None or not 0 < a.budget_usd <= MAX_BUDGET_USD:
            print(f"docs-baseline: a real run needs BUDGET (US dollars, above 0 and at most {MAX_BUDGET_USD:g}); "
                  "it makes no call without one. SCRIPTED=1 scores the scripted model instead.")  # fmt: skip
            return 2
        result_or_code = _real_run(a)
        if isinstance(result_or_code, int):
            return result_or_code
        result = result_or_code
    result["measuredAt"] = stamp
    out = a.out or OUT / f"{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(report(result))
    print(f"\nresult: {out}")
    return 0


def _real_run(a: argparse.Namespace) -> Json | int:
    api = _module("api_as", ROOT / "scripts" / "api_as.py")
    urls = api.addresses("local")
    session = api.token("local", a.role, urls)
    headers = {"Authorization": f"Bearer {session['token']}"}
    if session.get("team"):
        headers["X-Team-Id"] = session["team"]
    watcher = api.token("local", a.model_role, urls)
    model_headers = {"Authorization": f"Bearer {watcher['token']}", "X-Team-Id": str(watcher.get("team") or "")}
    built = gen.build_set()
    pages = look.build_pages()
    with httpx.Client(base_url=urls["models"], headers=model_headers, timeout=30) as models:
        model = loan.model_in_use(models)
        before = _alias_row(models)
    print(f"model: {model['line']}")
    if model["fake"] and not a.allow_fake:
        print("docs-baseline: stopped before any read; a fake model's answers measure nothing (--allow-fake runs it)")
        return 3
    worst = worst_case_usd(built.documents, pages, price=_price(before))
    if not within_budget(worst, a.budget_usd):
        why = "the alias has no price" if worst is None else f"it can cost up to ${worst:.2f}"
        print(f"docs-baseline: stopped before any upload; {why}, over the ${a.budget_usd:g} budget")
        return 2
    print(f"budget: at most ${worst:.2f} of ${a.budget_usd:g}")
    definitions = {k: spec["fields"] for k, spec in gen.KINDS.items()} | {p.truth["id"]: p.definitions for p in pages}
    docs = [(d.truth, d.data) for d in built.documents] + [(p.truth, p.data) for p in pages]
    readings: dict[str, Json] = {}
    extractions: dict[str, Json] = {}
    price = _price(before)
    since = datetime.now(UTC).isoformat()
    with (
        httpx.Client(base_url=urls["files"], headers=headers, timeout=300) as files,
        httpx.Client(base_url=urls["documents"], headers=headers, timeout=600) as documents,
        httpx.Client(base_url=urls["models"], headers=model_headers, timeout=30) as models,
    ):

        def one(truth: Json, data: bytes) -> tuple[Json, Json]:
            started = time.monotonic()
            got = _read_one((files, documents), truth, data, definitions[truth["type"]], a.timeout)
            e = got[1]
            error = f", {e['error']}" if e.get("error") else ""
            print(f"read {truth['id']}: {e.get('status')} {e.get('path') or ''} in {time.monotonic() - started:.0f}s"
                  f"{error}")  # fmt: skip
            return got

        def worst_of(truth: Json, data: bytes) -> float:
            doc = SimpleNamespace(truth={**truth, "format": truth.get("format", "pdf")}, data=data)
            return worst_case_usd([doc], [], price=price) or a.budget_usd

        done, stopped = read_within_budget(docs, one, lambda: calls_since(models, since), worst_of, a.budget_usd)
        spend = calls_since(models, since)
    for ident, (reading, extraction) in done.items():
        readings[ident], extractions[ident] = reading, extraction
    runs = cast(dict[str, int], spend.pop("runs"))
    spend["mostCallsPerRead"] = max(runs.values(), default=0)
    print(f"spend: {spend['calls']} calls, ${spend['costUsd']:.4f} metered at the alias price")
    if stopped:
        print(f"docs-baseline: {stopped}")
        docs = [(t, d) for t, d in docs if t["id"] in done]
    refuse_template(extractions)
    with httpx.Client(base_url=urls["models"], headers=model_headers, timeout=30) as models:
        after = _alias_row(models)
    if (before.get("modelId"), before.get("version")) != (after.get("modelId"), after.get("version")):
        print(f"docs-baseline: the alias changed during the run (v{before.get('version')} to v{after.get('version')});"
              " the numbers mix two models")  # fmt: skip
        return 5
    if all(e.get("status") == "failed" for e in extractions.values()):
        print("docs-baseline: every extraction failed, so no accuracy was measured")
        return 4
    truths = [t for t, _ in docs]
    return _result(
        Run(truths, definitions, readings, extractions),
        pages,
        built.seed,
        model | {"worstCaseUsd": worst, "spend": spend, "stopped": stopped},
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
