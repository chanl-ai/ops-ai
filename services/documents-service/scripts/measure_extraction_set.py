"""Measures extraction on the short-document set and the look-alike pages, per kind and field (`make docs-baseline`).

    uv run python services/documents-service/scripts/measure_extraction_set.py --budget-usd 10 [--as admin]
    uv run python services/documents-service/scripts/measure_extraction_set.py --scripted

A real run refuses to start without `--budget-usd` (at most MAX_BUDGET_USD). It reads the model and price of the
three aliases a read asks (`extract`, `extract-vision`, `extract-judge`; an unbound one answers from `default`), works
out the most the run can cost (per page one vision transcription; per document the first reader asked twice, the
second reader on the page images asked twice and one judge, each at its output cap), and stops before any upload
when that is over the budget or a price is unknown. Each extraction asks for page images (`pageImages`), and the run
stops at the first set-up refusal (no key, a refused key, an alias not cleared for images) and exits 6 when the
vision alias answered no call. Then, per document: one upload, one reading,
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
import re
import subprocess
import sys
import time
from collections.abc import Callable, Generator, Iterable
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
from ops_extract import checks, shapes  # noqa: E402
from ops_extract.result import scored, walked  # noqa: E402
from ops_extract.shapes import FieldDefinition  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from own_upload import own_upload_url  # noqa: E402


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
# The aliases a read asks, as documents-service names them (extraction.py STEP_ALIASES): the first reader on `extract`,
# the page transcription and the second reader on `extract-vision`, the judge on `extract-judge`.
ALIASES = ("extract", "extract-vision", "extract-judge")
# Refusals that come from how the stack is set up, not from a document: every later call would meet the same one, so
# the run stops at the first rather than spending the set's reads on calls that cannot answer.
SET_UP = ("provider_key_missing", "provider_auth_failed", "model_not_found", "model_unavailable",
          "shared_model_unavailable", "images_not_cleared", "alias_not_found", "price_required",
          "sensitivity_not_cleared")  # fmt: skip
MIME = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "tif": "image/tiff",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "odt": "application/vnd.oasis.opendocument.text", "rtf": "application/rtf", "html": "text/html",
        "eml": "message/rfc822", "csv": "text/csv", "txt": "text/plain", "md": "text/markdown"}  # fmt: skip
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


Price = tuple[float, float]


def worst_case_usd(
    documents: Iterable[Any],
    pages: Iterable[Any],
    *,
    price: Price | None,
    vision: Price | None = None,
    judge: Price | None = None,
    reading: bool = False,
) -> float | None:
    """The most the run can spend: per document, the prompt plus each page (text at about 4 characters a token, or an
    image), and the output cap, each asked ASKS times. With `reading` (page images on), also one vision transcription
    per page, the second reader on the page images asked ASKS times, and one judge on the images and the text. None
    when a price it needs is unknown."""
    if price is None or (reading and (vision is None or judge is None)):
        return None

    def usd(p: Price, tokens_in: int) -> float:
        return (tokens_in * p[0] + OUTPUT_CAP * p[1]) / 1_000_000

    total = 0.0
    for data, fmt, ident in [(d.data, d.truth["format"], d.truth["id"]) for d in documents] + [
        (p.data, "pdf", p.truth["id"]) for p in pages
    ]:
        if fmt in ("png", "jpg", "tif"):
            n = _frames(data)  # a multi-page TIFF counts each page
            text_tokens = n * IMAGE_PAGE_TOKENS
        elif fmt not in ("pdf", "docx"):
            n, text_tokens = 1, len(data) // 4 + IMAGE_PAGE_TOKENS
        else:
            texts = _texts(data, fmt, ident)
            n, text_tokens = len(texts), sum(len(t) // 4 + IMAGE_PAGE_TOKENS for t in texts.values())
        total += ASKS * usd(price, PROMPT_TOKENS + text_tokens)
        if reading and vision is not None and judge is not None:
            images = n * IMAGE_PAGE_TOKENS
            total += n * usd(vision, PROMPT_TOKENS + IMAGE_PAGE_TOKENS)
            total += ASKS * usd(vision, PROMPT_TOKENS + images)
            total += usd(judge, PROMPT_TOKENS + images + text_tokens)
    return round(total, 4)


def _frames(data: bytes) -> int:
    from PIL import Image  # noqa: PLC0415

    with Image.open(io.BytesIO(data)) as im:
        return int(getattr(im, "n_frames", 1))


def set_up_fault(error: Any) -> str | None:
    """The set-up refusal an extraction's error names, if any."""
    text = repr(error) if error else ""
    return next((code for code in SET_UP if code in text), None)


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
    The key has no cap of its own, so this is the only stop; it never sends a read that could cross it. A set-up
    refusal stops the run at the document that met it."""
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
        if fault := set_up_fault(done[truth["id"]][1].get("error")):
            return done, f"stopped at {truth['id']}: {fault}, a set-up refusal every call would meet"
    return done, None


def calls_since(models: httpx.Client, since: str) -> Json:
    """The read's calls metered since `since` (ISO time) on every alias it asks, from models-service's call log:
    count, tokens and cost at each alias's price, and calls and outcomes per alias. Every call in the window counts,
    another session's included, so the stop is never late."""
    total: Json = {"calls": 0, "inputTokens": 0, "outputTokens": 0, "costUsd": 0.0, "runs": {}, "aliases": {}}
    for alias in ALIASES:
        mine: Json = {"calls": 0, "costUsd": 0.0, "outcomes": {}, "models": []}
        page = 1
        while True:
            r = models.get("/v1/models/calls", params={"alias": alias, "pageSize": 100, "page": page})
            r.raise_for_status()
            body = r.json()["data"]
            rows = [c for c in body["data"] if c["createdAt"] >= since]
            for c in rows:
                cost = float(Decimal(str(c["cost"] or "0")))
                total["calls"] += 1
                total["inputTokens"] += int(c["inputTokens"] or 0)
                total["outputTokens"] += int(c["outputTokens"] or 0)
                total["costUsd"] += cost
                runs = cast(dict[str, int], total["runs"])
                runs[str(c["runId"])] = runs.get(str(c["runId"]), 0) + 1
                mine["calls"] += 1
                mine["costUsd"] += cost
                outcomes = cast(dict[str, int], mine["outcomes"])
                outcomes[str(c.get("outcome"))] = outcomes.get(str(c.get("outcome")), 0) + 1
                model = str(c.get("providerModel"))
                if model not in mine["models"]:
                    cast(list[str], mine["models"]).append(model)
            if len(rows) < len(body["data"]) or not body["pagination"]["hasNext"]:
                break
            page += 1
        cast(Json, total["aliases"])[alias] = mine
    return total


def _alias_rows(models: httpx.Client) -> dict[str, Json]:
    """Each alias a read asks, as models-service answers it: its own row, else `default`'s."""
    out: dict[str, Json] = {}
    for name in ALIASES:
        out[name] = {}
        for alias in (name, "default"):
            rows = loan._rows(models.get("/v1/models/aliases", params={"ids": alias}))
            if rows:
                out[name] = rows[0]
                break
    return out


def upload(files: httpx.Client, name: str, body: bytes, fmt: str) -> str:
    meta = {"name": name, "size": len(body), "mime": MIME[fmt], "purpose": "case_attachment"}
    ticket = loan._data(files.post("/v1/files/uploads", json=meta))
    files.put(own_upload_url(ticket["uploadUrl"]), headers=ticket.get("headers") or {}, content=body).raise_for_status()
    return str(loan._data(files.post(f"/v1/files/uploads/{ticket['fileId']}/complete"))["file"]["id"])


# Generated sets name rates `percent`; the product reads them as its `rate` type (21.4 from "21.4% APR"), and the
# set is scored with the same type, so a rate is compared as a number.
AS_PRINTED = {"percent": "rate"}


def as_product(fields: list[Json]) -> list[Json]:
    """`fields` with each leaf type the product lacks read as printed, groups and lists walked."""
    out: list[Json] = []
    for f in fields:
        g = dict(f)
        if g.get("type") in AS_PRINTED:
            g["type"] = AS_PRINTED[str(g["type"])]
        if isinstance(g.get("fields"), list):
            g["fields"] = as_product(cast(list[Json], g["fields"]))
        out.append(g)
    return out


def ensure_types(documents: httpx.Client, kinds: Json) -> dict[str, str]:
    """A document type per kind with a shape (fields, instructions, and no checks, so the readers are measured
    alone), made or given a new version; its id is `measure_<kind>` (a type id holds no hyphen)."""
    made: dict[str, str] = {}
    for kind, spec in kinds.items():
        if "shape" not in spec:
            continue
        type_id = f"measure_{kind}"
        shape = as_product(spec["shape"])
        version: Json = {"fields": shape, "instructions": spec.get("instructions"), "checks": []}
        r = documents.post("/v1/document-types", json={"id": type_id, "name": f"Measure {kind}", **version})
        if r.status_code == 409:
            r = documents.post(f"/v1/document-types/{type_id}/versions", json=version)
        if r.status_code >= 400:
            raise SystemExit(f"docs-baseline: the type {type_id} was refused: {r.status_code} {r.text[:400]}")
        made[kind] = type_id
    return made


def _read_one(
    clients: tuple[httpx.Client, httpx.Client],
    truth: Json,
    data: bytes,
    defs: list[Json],
    timeout: float,
    *,
    type_id: str | None = None,
) -> tuple[Json, Json]:
    files, documents = clients
    wait: Callable[..., Json] = loan._wait
    data_of: Callable[[httpx.Response], Any] = loan._data
    file_id = upload(files, truth.get("file") or f"{truth['id']}{gen.extension(truth)}", data, truth["format"])
    data_of(documents.post("/v1/documents/readings", json={"fileId": file_id, "ocr": "auto"}))
    reading = wait(lambda: data_of(documents.get(f"/v1/documents/readings/{file_id}")), ("done", "failed"), timeout,
                   f"{truth['id']} reading")  # fmt: skip
    # A kind with a shape reads through its document type, the only carrier of instructions; it has no templates.
    asked: Json = {"documentTypeId": type_id} if type_id else {"fields": as_product(defs)}
    body = {"fileId": file_id, "ocr": True, **asked, "pageImages": True}
    r = documents.post("/v1/documents/extractions", json=body)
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
    p.add_argument("--timeout", type=float, default=900)
    p.add_argument("--out", type=Path)
    p.add_argument("--set", dest="set_dir", type=Path, help="a generated set (set.json, <id>.truth.json, the files)")
    p.add_argument("--record", type=Path, help="with --set on a real model: write each reader reply for --replay")
    p.add_argument("--replay", type=Path, help="with --set: score recorded replies with no model call and no key")
    a = p.parse_args(argv)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    if a.scripted and a.set_dir:
        print("docs-baseline: SET runs only on a real model, or on recorded replies (REPLAY=<file>)")
        return 2
    if a.replay:
        if not a.set_dir:
            print("docs-baseline: REPLAY scores a set's recorded replies; give SET=<dir> too")
            return 2
        replay = replay_run(a.set_dir, a.replay)
        print("\n".join(structured_report(replay["structured"])))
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
    print(set_report(result) if a.set_dir else report(result))
    print(f"\nresult: {out}")
    return 0


class Signed(httpx.Auth):
    """A role's bearer token on every request, signed in again once when a request is refused with 401: the run
    outlasts a session."""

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


def load_set(folder: Path) -> tuple[list[tuple[Json, bytes]], dict[str, list[Json]]]:
    """A generated set's documents as (truth, bytes) and each kind's field definitions. The truth carries no page
    count, so a cited page is not checked against one."""
    index = json.loads((folder / "set.json").read_text())
    docs: list[tuple[Json, bytes]] = []
    for kind, spec in index["kinds"].items():
        for ident in spec["documents"]:
            meta = index["documents"][ident]
            held = cast(Json, json.loads((folder / f"{ident}.truth.json").read_text()))
            truth: Json = {"id": ident, "type": kind, "format": meta["format"], "file": meta["file"], "pages": 10_000,
                           "fields": held.get("fields") or []}  # fmt: skip
            if "values" in held:
                truth["values"] = held["values"]
            docs.append((truth, (folder / meta["file"]).read_bytes()))
    return docs, {k: as_product(spec.get("fields") or spec["shape"]) for k, spec in index["kinds"].items()}


def score_generated(truths: list[Json], definitions: dict[str, list[Json]], extractions: dict[str, Json]) -> Json:
    """The generated set scored as its bake-off was: by value (`document_types.matches`), a field expected empty
    correct only when it comes back empty, every field of a finished extraction counted as read."""
    rows: list[Json] = []
    for t in truths:
        extraction = extractions.get(t["id"]) or {"status": "not run"}
        done = extraction.get("status") == "done"
        records: list[Json] = loan._records(extraction) if done else []
        record: Json = records[0] if records else {}
        fields = {f["key"]: f for f in dated(definitions[t["type"]], None)}
        for want in t["fields"]:
            got = record.get(want["field"])
            found = cast(Json, got) if isinstance(got, dict) else None
            if want["value"] is None:
                empty = found is None or found.get("value") in (None, "")
                status = "unread" if not done else "correct" if empty else "wrong"
                row: Json = {"field": want["field"], "expected": None, "got": (found or {}).get("value"),
                             "status": status}  # fmt: skip
            else:
                definition = fields.get(want["field"], {"key": want["field"], "type": "text"})
                row = score_field(definition, want, t["pages"], found, read=done)
            rows.append({"kind": t["type"], "document": t["id"], "format": t["format"], **row})
    by = {k: tally([r for r in rows if r["kind"] == k]) for k in dict.fromkeys(t["type"] for t in truths)}
    formats = {f: tally([r for r in rows if r["format"] == f]) for f in dict.fromkeys(t["format"] for t in truths)}
    return {"total": tally(rows), "byKind": by, "byFormat": formats, "fields": rows}


# ── a set with groups and lists (round 3's shapes): header leaves, rows and cells, under both comparisons ──


def loose(text: Any) -> str:
    """Text once case, edge punctuation and spaces around - or / are ignored: layout noise, not a wrong read. The
    looser comparison lives here, in the scorer only; the service's checks never use it."""
    folded = " ".join(str(text).lower().split())
    return re.sub(r"\s*([-/])\s*", r"\1", folded).strip(" ,.;:")


def compare(strict: bool) -> Callable[[Json, Any, Json], bool]:
    """`strict`: the value as the service normalised it matches the truth (`document_types.matches`). Loose also
    accepts the printed value or the value equal to the truth once `loose` folds both."""

    def same(definition: Json, want: Any, got: Json) -> bool:
        value = got.get("value")
        if want is None or value is None:
            return want is None and value in (None, "")
        if matches(cast(FieldDefinition, definition), want, value):
            return True
        if strict:
            return False
        return loose(want) in (loose(value), loose(got.get("extractedValue") or ""))

    return same


def _at(values: Any, path: str) -> Any:
    for part in path.split("."):
        values = cast(Json, values).get(part) if isinstance(values, dict) else None
    return values


def align(
    want: list[Json], got: list[Json], cols: list[Json], same: Callable[[Json, Any, Json], bool]
) -> dict[int, int | None]:
    """Truth row i to a read row: by order when at least half the cells match, else the best unused row matching at
    least half (round 3's `align`), else none."""
    need = (len(cols) + 1) // 2

    def score(t: Json, g: Json) -> int:
        return sum(same(c, t.get(c["key"]), g.get(c["key"]) or {}) for c in cols)

    pair: dict[int, int | None] = {}
    used: set[int] = set()
    for i in range(min(len(want), len(got))):
        if score(want[i], got[i]) >= need:
            pair[i] = i
            used.add(i)
    for i, t in enumerate(want):
        if i in pair:
            continue
        best, top = None, need - 1
        for j, g in enumerate(got):
            if j not in used and (s := score(t, g)) > top:
                best, top = j, s
        pair[i] = best
        if best is not None:
            used.add(best)
    return pair


def score_list(want: list[Json], got: list[Json], cols: list[Json], same: Callable[[Json, Any, Json], bool]) -> Json:
    """Cells right after alignment; a missing row counts all its cells wrong, an extra one fails the row count."""
    pair = align(want, got, cols, same)
    ok, misses = 0, cast(list[Json], [])
    for i, t in enumerate(want):
        g = got[j] if (j := pair[i]) is not None else None
        for c in cols:
            cell = cast(Json, (g or {}).get(c["key"]) or {})
            if g is not None and same(c, t.get(c["key"]), cell):
                ok += 1
            else:
                misses.append({"row": i, "column": c["key"], "want": t.get(c["key"]),
                               "got": cell.get("extractedValue") if g is not None else "<row missing>"})  # fmt: skip
    return {"cells": len(want) * len(cols), "ok": ok, "rows": len(want), "read": len(got), "misses": misses}


def score_structured(truth: Json, shape: list[Json], extraction: Json, *, strict: bool) -> Json:
    """One document of a set with `values` truth: every header leaf (plain fields and group leaves), every cell and
    every list's row count. Exact means all three are right. Scored from the stored answer, before any correction."""
    same = compare(strict)
    done = extraction.get("status") == "done"
    fields = cast(Json, extraction.get("fields") or {}) if done else {}
    got_leaves = dict(walked(fields))
    want = cast(Json, truth["values"])
    header: list[Json] = [
        {
            "field": path,
            "want": _at(want, path),
            "got": got_leaves.get(path, {}).get("extractedValue"),
            "ok": done and same(cast(Json, f), _at(want, path), got_leaves.get(path, {})),
        }
        for path, f in shapes.leaves(cast(list[FieldDefinition], shape))
        if "[" not in path
    ]
    lists: Json = {}
    for f in shape:
        if f.get("type") != "list":
            continue
        cols = [c for c in f["fields"] if c.get("type") not in ("group", "list")]
        rows = cast(list[Json], cast(Json, fields.get(f["key"]) or {}).get("rows") or [])
        got = [cast(Json, r.get("cells") or {}) for r in rows]
        lists[f["key"]] = score_list(cast(list[Json], want.get(f["key"]) or []), got, cols, same)
    exact = all(h["ok"] for h in header) and all(
        x["ok"] == x["cells"] and x["read"] == x["rows"] for x in lists.values()
    )
    return {"document": truth["id"], "kind": truth["type"], "header": header, "lists": lists, "exact": exact}


def structured_totals(docs: list[Json]) -> Json:
    head = [h for d in docs for h in d["header"]]
    lists = [x for d in docs for x in d["lists"].values()]
    cells = sum(x["cells"] for x in lists)

    def share(n: int, of: int) -> float:
        return round(n / of, 4) if of else 0.0

    return {
        "header": share(sum(h["ok"] for h in head), len(head)),
        "cells": share(sum(x["ok"] for x in lists), cells),
        "rowCounts": share(sum(x["read"] == x["rows"] for x in lists), len(lists)),
        "wholeDocuments": share(sum(d["exact"] for d in docs), len(docs)),
        "exact": sum(d["exact"] for d in docs),
        "documents": len(docs),
    }


def score_structured_set(truths: list[Json], kinds: Json, extractions: dict[str, Json]) -> Json:
    """Every document under both comparisons, each reported (the bar is read on strict)."""
    out: Json = {}
    for name, strict in (("strict", True), ("loose", False)):
        docs = [
            score_structured(
                t, kinds[t["type"]]["shape"], extractions.get(t["id"]) or {"status": "not run"}, strict=strict
            )
            for t in truths
        ]
        out[name] = {"total": structured_totals(docs), "documents": docs}
    return out


def structured_report(scored: Json) -> list[str]:
    lines = ["comparison  header  cells  row counts  whole documents"]
    for name in ("strict", "loose"):
        t = scored[name]["total"]
        lines.append(f"{name:<11} {t['header']:>6.1%} {t['cells']:>6.1%} {t['rowCounts']:>11.1%} "
                     f"{t['exact']}/{t['documents']} ({t['wholeDocuments']:.1%})")  # fmt: skip
    for d in scored["strict"]["documents"]:
        if d["exact"]:
            continue
        lines += [
            f"  {d['document']} {h['field']}: want {h['want']!r} got {h['got']!r}" for h in d["header"] if not h["ok"]
        ]
        for name, x in d["lists"].items():
            if x["read"] != x["rows"]:
                lines.append(f"  {d['document']} {name}: {x['read']} rows, want {x['rows']}")
            lines += [f"  {d['document']} {name}[{m['row']}].{m['column']}: want {m['want']!r} got {m['got']!r}"
                      for m in x["misses"][:10]]  # fmt: skip
    return lines


def kinds_of(folder: Path) -> Json:
    """Each kind's spec in a set: `shape`, `instructions` and `checks` for a kind measured with groups and lists."""
    return cast(Json, json.loads((folder / "set.json").read_text())["kinds"])


def _leaf_reply(r: Json) -> Json:
    citation = cast(Json, r.get("citation") or {})
    return {"value": r.get("extractedValue"), "quote": citation.get("quote"), "page": citation.get("page")}


def reply_of(shape: list[Json], fields: Json) -> Json:
    """The reader's reply a stored answer came from, rebuilt from what it keeps (each leaf's and cell's value as
    printed, its quote and page): what `--record` writes and `--replay` scores again with no model call."""
    out: Json = {}
    for f in shape:
        r = cast(Json, fields.get(f["key"]) or {})
        if f.get("type") == "group":
            out[f["key"]] = reply_of(f["fields"], cast(Json, r.get("fields") or {}))
        elif f.get("type") == "list":
            rows: list[Json] = []
            for row in cast(list[Json], r.get("rows") or []):
                cells = cast(Json, row.get("cells") or {})
                rows.append({"quote": row.get("quote"), "page": row.get("page"),
                             "cells": {k: cast(Json, c).get("extractedValue") for k, c in cells.items()}})  # fmt: skip
            out[f["key"]] = {"rows": rows}
        else:
            out[f["key"]] = _leaf_reply(r)
    return out


def replayed(shape: list[Json], reply: Json, texts: dict[int, str]) -> Json:
    """A recorded reply scored by the service's own scorer (`ops_extract.result.scored`), as a read with no second
    reader scores it: keyless, so a change to the scoring or the shapes is measured without a model call."""
    status, out = scored(cast(list[FieldDefinition], shape), reply, texts, set(), file_id="replayed", many=False,
                         review_below=None, floor=0.6)  # fmt: skip
    return {"status": "done", "outcome": status, **out}


def replay_run(folder: Path, recording: Path) -> Json:
    """Every document of a set scored from its recorded reply, with no network."""
    docs, _ = load_set(folder)
    kinds = kinds_of(folder)
    replies = cast(Json, json.loads(recording.read_text())["replies"])
    extractions: dict[str, Json] = {}
    for truth, data in docs:
        if truth["id"] in replies and "shape" in kinds[truth["type"]]:
            paged = truth["format"] in ("pdf", "docx")
            texts = _texts(data, truth["format"], truth["id"]) if paged else {1: data.decode("utf-8", "ignore")}
            extractions[truth["id"]] = replayed(kinds[truth["type"]]["shape"], replies[truth["id"]], texts)
    truths = [t for t, _ in docs if t["id"] in extractions]
    return {
        "set": str(folder),
        "replay": str(recording),
        "structured": score_structured_set(truths, kinds, extractions),
    }


def set_report(result: Json) -> str:
    spend = cast(Json, cast(Json, result["model"]).get("spend") or {})
    lines = [f"model: {result['model'].get('line')}", f"commit: {result.get('commit')}",
             f"spend: {spend.get('calls')} calls, ${float(spend.get('costUsd') or 0):.4f}, "
             f"{spend.get('secondsPerDoc')} s/doc", ""]  # fmt: skip
    for name, group in (("kind", result["byKind"]), ("format", result["byFormat"])):
        lines.append(f"{name:<18} correct  wrong missing rejected unread")
        for k, c in group.items():
            lines.append(f"{k:<18} {c['correct']:>3}/{c['total']:<4} {c['wrong']:>5} {c['missing']:>7} "
                         f"{c['rejected']:>8} {c['unread']:>6}")  # fmt: skip
        lines.append("")
    t = result["total"]
    lines.append(f"Set {t['correct']}/{t['total']} ({t['accuracy']:.1%})")
    lines += [f"  {r['document']} {r['field']}: {r['status']} want {r['expected']!r} got {r['got']!r}"
              for r in result["fields"] if r["status"] != "correct"]  # fmt: skip
    return "\n".join(lines)


def _real_run(a: argparse.Namespace) -> Json | int:
    api = _module("api_as", ROOT / "scripts" / "api_as.py")
    urls = api.addresses("local")
    session = api.token("local", a.role, urls)
    headers = {"X-Team-Id": str(session.get("team") or "")}
    watcher = api.token("local", a.model_role, urls)
    model_headers = {"X-Team-Id": str(watcher.get("team") or "")}
    auth, model_auth = Signed(api, urls, a.role), Signed(api, urls, a.model_role)
    built = gen.build_set()
    pages = look.build_pages()
    with httpx.Client(base_url=urls["models"], headers=model_headers, auth=model_auth, timeout=30) as models:
        model = loan.model_in_use(models)
        before = _alias_rows(models)
    print(f"model: {model['line']}")
    for name in ALIASES[1:]:
        row = before[name]
        print(f"  {name}: {row.get('modelId')} (alias {row.get('name')} v{row.get('version')}, "
              f"images {'cleared' if row.get('images') else 'not cleared'})")  # fmt: skip
    if model["fake"] and not a.allow_fake:
        print("docs-baseline: stopped before any read; a fake model's answers measure nothing (--allow-fake runs it)")
        return 3
    price, vision, judge = (_price(before[n]) for n in ALIASES)
    worst = worst_case_usd(built.documents, pages, price=price, vision=vision, judge=judge, reading=True)
    if not within_budget(worst, a.budget_usd):
        why = "an alias has no price" if worst is None else f"it can cost up to ${worst:.2f}"
        print(f"docs-baseline: stopped before any upload; {why}, over the ${a.budget_usd:g} budget")
        return 2
    print(f"budget: at most ${worst:.2f} of ${a.budget_usd:g}")
    definitions = {k: spec["fields"] for k, spec in gen.KINDS.items()} | {p.truth["id"]: p.definitions for p in pages}
    docs = [(d.truth, d.data) for d in built.documents] + [(p.truth, p.data) for p in pages]
    if a.set_dir:
        docs, definitions = load_set(a.set_dir)
        set_docs = [SimpleNamespace(truth=t, data=d) for t, d in docs]
        worst = worst_case_usd(set_docs, [], price=price, vision=vision, judge=judge, reading=True)
        if not within_budget(worst, a.budget_usd):
            print(f"docs-baseline: stopped before any upload; the set can cost up to ${worst or 0:.2f}, "
                  f"over the ${a.budget_usd:g} budget")  # fmt: skip
            return 2
        print(f"set: {len(docs)} documents from {a.set_dir}, at most ${worst:.2f}")
    readings: dict[str, Json] = {}
    extractions: dict[str, Json] = {}
    seconds: dict[str, float] = {}
    since = datetime.now(UTC).isoformat()
    with (
        httpx.Client(base_url=urls["files"], headers=headers, auth=auth, timeout=300) as files,
        httpx.Client(base_url=urls["documents"], headers=headers, auth=auth, timeout=600) as documents,
        httpx.Client(base_url=urls["models"], headers=model_headers, auth=model_auth, timeout=30) as models,
    ):
        typed = ensure_types(documents, kinds_of(a.set_dir)) if a.set_dir else {}

        def one(truth: Json, data: bytes) -> tuple[Json, Json]:
            started = time.monotonic()
            asked = definitions[truth["type"]]
            got = _read_one((files, documents), truth, data, asked, a.timeout, type_id=typed.get(truth["type"]))
            seconds[truth["id"]] = round(time.monotonic() - started, 1)
            e = got[1]
            error = f", {e['error']}" if e.get("error") else ""
            print(f"read {truth['id']}: {e.get('status')} {e.get('path') or ''} in {seconds[truth['id']]:.0f}s"
                  f"{error}")  # fmt: skip
            return got

        def worst_of(truth: Json, data: bytes) -> float:
            doc = SimpleNamespace(truth={**truth, "format": truth.get("format", "pdf")}, data=data)
            return worst_case_usd([doc], [], price=price, vision=vision, judge=judge, reading=True) or a.budget_usd

        done, stopped = read_within_budget(docs, one, lambda: calls_since(models, since), worst_of, a.budget_usd)
        spend = calls_since(models, since)
    for ident, (reading, extraction) in done.items():
        readings[ident], extractions[ident] = reading, extraction
    runs = cast(dict[str, int], spend.pop("runs"))
    spend["mostCallsPerRead"] = max(runs.values(), default=0)
    spend["secondsPerDoc"] = round(sum(seconds.values()) / max(len(seconds), 1), 1)
    print(f"spend: {spend['calls']} calls, ${spend['costUsd']:.4f} metered at the alias prices")
    for name, mine in cast(dict[str, Json], spend["aliases"]).items():
        print(f"  {name}: {mine['calls']} calls, ${mine['costUsd']:.4f}, {mine['models']}, {mine['outcomes']}")
    if stopped:
        print(f"docs-baseline: {stopped}")
        docs = [(t, d) for t, d in docs if t["id"] in done]
    refuse_template(extractions)
    with httpx.Client(base_url=urls["models"], headers=model_headers, auth=model_auth, timeout=30) as models:
        after = _alias_rows(models)
    for name in ALIASES:
        b, f = before[name], after[name]
        if (b.get("modelId"), b.get("version")) != (f.get("modelId"), f.get("version")):
            print(f"docs-baseline: {name} changed during the run (v{b.get('version')} to v{f.get('version')});"
                  " the numbers mix two models")  # fmt: skip
            return 5
    answered = {
        n: cast(dict[str, int], m["outcomes"]).get("ok", 0) for n, m in cast(dict[str, Json], spend["aliases"]).items()
    }
    if stopped and "set-up refusal" in stopped:
        return 6
    if not answered["extract-vision"]:
        print("docs-baseline: the vision alias answered no call, so the reading layer was not measured")
        return 6
    if all(e.get("status") == "failed" for e in extractions.values()):
        print("docs-baseline: every extraction failed, so no accuracy was measured")
        return 4
    truths = [t for t, _ in docs]
    aliases = {n: {k: before[n].get(k) for k in ("name", "modelId", "version", "images")} for n in ALIASES}
    if a.set_dir:
        kinds = kinds_of(a.set_dir)
        shaped = [t for t in truths if "values" in t and "shape" in kinds[t["type"]]]
        scored = score_generated([t for t in truths if t not in shaped], definitions, extractions)
        if shaped:
            scored["structured"] = score_structured_set(shaped, kinds, extractions)
            print("\n".join(structured_report(scored["structured"])))
        if a.record:
            replies = {
                t["id"]: reply_of(kinds[t["type"]]["shape"], cast(Json, extractions[t["id"]].get("fields") or {}))
                for t in shaped
                if extractions.get(t["id"], {}).get("status") == "done"
            }
            a.record.write_text(json.dumps({"set": str(a.set_dir), "replies": replies}, indent=2) + "\n")
            print(f"recorded {len(replies)} replies: {a.record}")
        commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True,
                                text=True, check=False)  # fmt: skip
        return scored | {"commit": commit.stdout.strip(), "set": str(a.set_dir),
                         "model": model | {"spend": spend, "stopped": stopped, "aliases": aliases, "seconds": seconds},
                         "extractions": extractions}  # fmt: skip
    return _result(
        Run(truths, definitions, readings, extractions),
        pages,
        built.seed,
        model | {"worstCaseUsd": worst, "spend": spend, "stopped": stopped, "aliases": aliases, "seconds": seconds},
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
