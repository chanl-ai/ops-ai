"""The short-document extraction test set (scripts/make_extraction_set.py), by failure mode: a committed answer key
that no longer matches what the generator draws, or a value it records that is not printed on the page it names (1); a
rebuild that changes the files, so two measurements read different documents, or a seed that changes nothing (2); a
page without the synthetic banner, or a name, ID number or phone number that could belong to someone real (3). The
scorer (scripts/measure_extraction_set.py), through the service's own field checks on a scripted model's answers: a
value on a page the model never saw scored correct (4); a value the field's rules refused counted as missing (5); a
value read with its printed label scored wrong (6); a value cited from a page the document does not have scored correct,
or scored wrong with no reason (7); a failed kind that drops out of the totals, or an overall that is not the sum of
the kind tables (8); a real run with no budget, or a budget over the cap, that starts anyway. The look-alike pages
(scripts/make_look_alike_pages.py): each page's own check passing a wrong answer (a dropped row, years not summing to
100, a lost micro sign or merged symbol, struck text read as current)."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import re
import sys
from pathlib import Path
from typing import Any

import pdfplumber
import pytest

from ops_extract.checks import fold
from ops_ingest.reading.parsed import ParsedFile

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def script(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gen = script("make_extraction_set")
BUILT = gen.build_set()
look = script("make_look_alike_pages")
PAGES = look.build_pages()
measure = script("measure_extraction_set")


def page_texts(doc: Any) -> dict[int, str]:
    """Each page's text as the reader gets it: the text layer of the PDF a file was drawn from (a scan and a photo
    keep their clean source), and the reader's own pages for a Word file."""
    if doc.truth["format"] == "docx":
        parsed = ParsedFile(doc.data, filename=f"{doc.truth['id']}.docx", mime_type=DOCX)
        return {n: parsed.page(n).text for n in range(1, parsed.facts.page_count + 1)}
    with pdfplumber.open(io.BytesIO(doc.source)) as pdf:
        return {n: p.extract_text() or "" for n, p in enumerate(pdf.pages, start=1)}


def test_1_truth_is_what_the_generator_draws_on_each_page() -> None:
    # The committed answer key is the generator's own output, file for file.
    assert gen.committed() == gen.files(BUILT), "run make_extraction_set.py --write-truth and commit the result"
    kinds = {d.truth["type"] for d in BUILT.documents}
    assert len(BUILT.documents) == 20 and len(kinds) == 5
    for kind in kinds:
        docs = [d.truth for d in BUILT.documents if d.truth["type"] == kind]
        assert sum(d["scan"] for d in docs) == 1, f"{kind}: one image-only scan"
        assert sum(d["format"] in ("png", "docx") for d in docs) == 1, f"{kind}: one photo or Word file"
        assert len({d["layout"] for d in docs}) == 2, f"{kind}: two layouts"
    absent: list[str] = []
    for doc in BUILT.documents:
        texts = {n: fold(t) for n, t in page_texts(doc).items()}
        assert len(texts) == doc.truth["pages"], f"{doc.truth['id']}: page count"
        absent += [
            f"{doc.truth['id']}.{f['field']} p{f['page']}"
            for f in doc.truth["fields"]
            if not f.get("handwritten") and fold(f["value"]) not in texts.get(f["page"], "")
        ]
    assert not absent, absent
    # The look-alike pages: the same, with each struck word, and a value's number and unit, found apart.
    assert look.committed() == look.files(PAGES), "run make_look_alike_pages.py --write-truth and commit the result"
    for page in PAGES:
        text = fold(page_texts_pdf(page.data)[1])
        for f in page.truth["fields"]:
            wanted = f.get("struckWords") or f.get("cells") or ([] if f.get("handwritten") else [f["value"]])
            assert all(fold(v) in text for v in wanted), f"{page.truth['id']}.{f['field']} not on the page"


def page_texts_pdf(data: bytes) -> dict[int, str]:
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return {n: p.extract_text() or "" for n, p in enumerate(pdf.pages, start=1)}


def digests(built: Any) -> dict[str, str]:
    return {d.truth["id"]: hashlib.sha256(d.data).hexdigest() for d in built.documents}


def test_2_same_seed_same_bytes_and_another_seed_differs() -> None:
    again = digests(gen.build_set())
    assert again == digests(BUILT)
    formats = {(d.truth["format"], d.truth["scan"], d.truth["fax"]) for d in BUILT.documents}
    assert {("pdf", False, False), ("pdf", False, True), ("pdf", True, True), ("png", False, False)} <= formats
    assert ("docx", False, False) in formats
    other = digests(gen.build_set(gen.SEED + 1, kinds=["invoice"]))
    assert all(other[k] != again[k] for k in other), "another seed draws other documents"
    pages, moved = [p.data for p in look.build_pages()], [p.data for p in look.build_pages(look.SEED + 1)]
    assert pages == [p.data for p in PAGES]
    assert all(a != b for a, b in zip(pages, moved, strict=True))


PHONE = re.compile(r"\d{3}-\d{4}")


def test_3_banner_on_every_page_and_only_invented_names_and_numbers() -> None:
    names = gen.invented_names()
    for doc in BUILT.documents:
        ident = doc.truth["id"]
        texts = page_texts(doc)
        assert all(gen.BANNER in t for t in texts.values()), f"{ident}: a page without the banner"
        phones = [m for t in texts.values() for m in PHONE.findall(t)]
        assert all(re.fullmatch(r"555-01\d\d", p) for p in phones), f"{ident}: {phones}"
        for f in doc.truth["fields"]:
            if f["field"] in gen.NAME_FIELDS:
                assert f["value"] in names, f"{ident}.{f['field']} {f['value']!r} is not invented"
            if f["field"] in gen.ID_FIELDS:
                assert f["value"].startswith("ZZ"), f"{ident}.{f['field']} {f['value']!r}"
    for page in PAGES:
        assert gen.BANNER in page_texts_pdf(page.data)[1], f"{page.truth['id']}: no banner"
        values = {f["field"]: f["value"] for f in page.truth["fields"]}
        for key in ("plaintiff", "defendant"):
            assert key not in values or values[key] in names, f"{key} {values.get(key)!r} is not invented"
        assert all(v.startswith("ZZ") for k, v in values.items() if k == "case_number")


# ── the scorer, on a scripted model's answers sent through the service's own field checks ──

SET = gen.set_json(BUILT)


def doc(ident: str) -> Any:
    return next(d for d in BUILT.documents if d.truth["id"] == ident)


def scored(ident: str, answers: dict[str, Any], *, texts: dict[int, str] | None = None, **read: Any) -> dict[str, Any]:
    """Each field's row for one document: right answers on their own pages unless `answers` says otherwise."""
    d = doc(ident)
    pages = texts if texts is not None else page_texts(d)
    definitions = SET["kinds"][d.truth["type"]]["fields"]
    said = {f["field"]: {"value": f["value"], "page": f["page"]} for f in d.truth["fields"]} | answers
    extraction = measure.scripted_extraction(pages, definitions, said, **read)
    rows = measure.score_document(d.truth, definitions, measure.reading_of(pages), extraction, measure.matches)
    return {r["field"]: r for r in rows}


def test_4_an_unread_page_is_never_correct() -> None:
    # application_form-1: signed_date sits on page 3, the rest on pages 1 and 2; every answer is right.
    assert {r["status"] for r in scored("application_form-1", {}).values()} == {"correct"}
    texts = page_texts(doc("application_form-1"))
    blank = scored("application_form-1", {}, texts={**texts, 3: ""})
    assert blank["signed_date"]["status"] == "unread" and blank["applicant_name"]["status"] == "correct"
    stopped = scored("application_form-1", {}, read_pages=2)
    assert stopped["signed_date"]["status"] == "unread"


def test_5_rejected_is_counted_apart_from_missing() -> None:
    rows = scored("invoice-1", {"due_date": {"value": "41/18/2026", "page": 1}, "tax": {"value": None, "page": 3}})
    assert rows["due_date"]["status"] == "rejected", rows["due_date"]
    assert rows["tax"]["status"] == "missing"
    tally = measure.tally(list(rows.values()))
    assert (tally["rejected"], tally["missing"], tally["correct"]) == (1, 1, 5)


def test_6_a_value_read_with_its_label_scores_correct() -> None:
    want = next(f["value"] for f in doc("invoice-2").truth["fields"] if f["field"] == "invoice_no")
    rows = scored("invoice-2", {"invoice_no": {"value": f"Invoice No: {want}", "page": 1, "quote": want}})
    assert rows["invoice_no"]["status"] == "correct", rows["invoice_no"]
    assert rows["invoice_no"]["citedExact"]


def test_7_a_page_outside_the_document_is_wrong_and_says_why() -> None:
    # application_form-1 has 3 pages; the right date cited from page 9.
    rows = scored("application_form-1", {"signed_date": {"value": doc_value("application_form-1", "signed_date"),
                                                         "page": 9}})  # fmt: skip
    row = rows["signed_date"]
    assert row["status"] == "wrong" and row["why"] == "cited a page outside the document", row
    result = measure.scripted_run(
        only=["application_form-1"], script={("application_form-1", "signed_date"): {"page": 9}}
    )
    line = next(x for x in measure.report(result).splitlines() if "application_form-1.signed_date" in x)
    assert line.endswith("(cited a page outside the document)"), line


def doc_value(ident: str, key: str) -> str:
    return next(f["value"] for f in doc(ident).truth["fields"] if f["field"] == key)


def test_8_a_failed_kind_counts_unread_and_the_overall_is_the_sum_of_kinds() -> None:
    result = measure.scripted_run(failed=["pay_slip"])
    slip = result["byKind"]["pay_slip"]
    assert slip["unread"] == slip["total"] > 0 and slip["correct"] == 0
    kinds = [result["byKind"][k] for k in SET["kinds"]]
    for status in (*measure.STATUSES, "total", "citedExact"):
        assert result["total"][status] == sum(k[status] for k in kinds), status
    average = sum(k["accuracy"] for k in kinds) / len(kinds)
    assert result["averageAcrossKinds"] == round(average, 4)
    # A scripted model's figures prove the wiring only; they are never printed as accuracy.
    printed = measure.report(result).splitlines()
    assert printed[0].startswith("WIRING CHECK"), printed[0]
    assert not any("correct (" in line or "average across kinds" in line for line in printed), printed
    # A real run that read with a template measures the template, not the model.
    with pytest.raises(SystemExit, match="template"):
        measure.refuse_template({"invoice-1": {"status": "done", "path": "template"}})


def test_a_real_run_needs_a_budget_within_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_run(_: Any) -> int:
        raise AssertionError("a refused budget reached the stack")

    # A broken guard must fail here, never reach a stack that may be bound to a paid model.
    monkeypatch.setattr(measure, "_real_run", no_run)
    assert measure.main([]) == 2  # no budget, no scripted flag: refused before any call
    assert measure.main(["--budget-usd", "10.01"]) == 2
    assert measure.main(["--budget-usd", "0"]) == 2
    worst = measure.worst_case_usd(BUILT.documents[:2], PAGES[:1], price=(1.25, 10.0))
    assert worst > 0
    assert measure.within_budget(worst, worst) and not measure.within_budget(worst, worst * 0.99)
    assert not measure.within_budget(None, 10.0), "an unknown price is never within budget"
    # With page images on, a one-page image adds its vision transcription, the second reader asked twice on the image
    # and the judge on the image and the page: 3000 prompt and 2000 image tokens each, the judge 2000 more.
    image = [d for d in BUILT.documents if d.truth["format"] == "png"][:1]
    alone = measure.worst_case_usd(image, [], price=(1.25, 10.0))
    read = measure.worst_case_usd(image, [], price=(1.25, 10.0), vision=(1.0, 5.0), judge=(3.0, 15.0), reading=True)
    extra = 3 * (5000 * 1.0 + 8000 * 5.0) / 1e6 + (7000 * 3.0 + 8000 * 15.0) / 1e6
    assert alone is not None and read == round(alone + extra, 4), (alone, read, extra)
    assert measure.worst_case_usd(BUILT.documents[:1], [], price=(1.25, 10.0), vision=None, reading=True) is None


def test_a_real_run_stops_before_the_document_that_could_cross_the_budget() -> None:
    """The key has no cap of its own: the spend metered so far plus the next document's worst case decides each read."""
    log = {"calls": 0, "inputTokens": 0, "outputTokens": 0, "costUsd": 0.0}
    read: list[str] = []

    def one(truth: dict[str, Any], _data: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
        read.append(truth["id"])
        log.update(calls=log["calls"] + 2, costUsd=log["costUsd"] + 3.0)  # each read bills $3
        return {}, {"status": "succeeded"}

    def worst_of(_truth: dict[str, Any], _data: bytes) -> float:
        return 2.0

    docs: list[tuple[dict[str, Any], bytes]] = [({"id": f"d{i}"}, b"") for i in range(5)]
    done, stopped = measure.read_within_budget(docs, one, lambda: dict(log), worst_of, 10.0)
    # After three reads $9 is spent; the fourth could reach $11, so it is never sent.
    assert read == ["d0", "d1", "d2"] and list(done) == ["d0", "d1", "d2"]
    assert stopped is not None and stopped.startswith("stopped before d3: $9.00 spent"), stopped


def test_a_real_run_stops_at_the_first_set_up_refusal() -> None:
    """A refused key fails every later call the same way, so the run stops at the first document that met it."""
    read: list[str] = []

    def one(truth: dict[str, Any], _data: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
        read.append(truth["id"])
        return {}, {"status": "failed", "error": {"code": "model_unreachable", "message": "provider_auth_failed"}}

    docs: list[tuple[dict[str, Any], bytes]] = [({"id": f"d{i}"}, b"") for i in range(3)]
    zero = {"calls": 0, "costUsd": 0.0}

    def worst_of(_truth: dict[str, Any], _data: bytes) -> float:
        return 0.1

    _done, stopped = measure.read_within_budget(docs, one, lambda: zero, worst_of, 10.0)
    assert read == ["d0"] and stopped is not None and "provider_auth_failed" in stopped, stopped


# ── the look-alike pages' own checks: each is passed a right answer and a hand-made wrong one ──


def answer(page: Any, **changed: Any) -> dict[str, Any]:
    """A service-shaped answer: every field right, marked for review, then `changed` (a value, or a whole field)."""
    got = {f["field"]: {"value": f["value"], "needsReview": True} for f in page.truth["fields"]}
    for key, v in changed.items():
        got[key] = v if isinstance(v, dict) else {**got.get(key, {}), "value": v}
    return got


def page(ident: str) -> Any:
    return next(p for p in PAGES if p.truth["id"] == ident)


def failed(ident: str, got: dict[str, Any]) -> list[str]:
    return [f"{c['check']}: {c['why']}" for c in look.check(page(ident).truth, got) if not c["ok"]]


def test_annual_report_a_dropped_row_or_column_flags_its_total() -> None:
    p = page("annual_report")
    assert failed("annual_report", answer(p)) == []
    wrong = failed("annual_report", answer(p, revenue_orchard_tours_2026=None))
    assert len(wrong) == 1, wrong
    assert wrong[0].startswith("revenue 2026 total equals its rows: rows revenue_orchard_tours_2026 not read"), wrong
    # The whole 2025 column of the expenses table dropped, its total included.
    column = {
        f["field"]: None
        for f in p.truth["fields"]
        if f["field"].startswith("expenses_") and f["field"].endswith("_2025")
    }
    assert len(column) == len(look.EXPENSES) + 1
    wrong = failed("annual_report", answer(p, **column))
    assert len(wrong) == 1 and wrong[0].startswith("expenses 2025 total equals its rows: rows expenses_labour_2025"), (
        wrong
    )
    assert wrong[0].endswith("no total read"), wrong


def test_research_chart_each_year_sums_to_100() -> None:
    p = page("research_chart")
    assert failed("research_chart", answer(p)) == []
    right = int(next(f["value"] for f in p.truth["fields"] if f["field"] == "share_car_2024"))
    wrong = failed("research_chart", answer(p, share_car_2024=str(right + 9)))
    assert wrong == [f"2024 sums to 100: 2024 sums to {100 + 9}"], wrong
    # Within one point is a rounding difference, not a misread.
    assert failed("research_chart", answer(p, share_car_2024=str(right + 1))) == []


def test_datasheet_keeps_units_and_the_merged_symbol() -> None:
    p = page("datasheet")
    assert failed("datasheet", answer(p)) == []
    greek = {k: v.replace("\u00b5", "\u03bc") for k, v in ((f["field"], f["value"]) for f in p.truth["fields"])}
    assert failed("datasheet", answer(p, **greek)) == [], "the Greek mu is the same unit"
    iq = next(f["value"] for f in p.truth["fields"] if f["field"] == "quiescent_current_no_load_value")
    wrong = failed("datasheet", answer(p, quiescent_current_no_load_value=iq.replace("\u00b5A", "uA"),
                                       quiescent_current_full_load_symbol=None,
                                       thermal_shutdown_value="160 C"))  # fmt: skip
    assert wrong == [
        "quiescent_current_full_load_symbol inherits IQ: read None",
        f"quiescent_current_no_load_value keeps \u00b5A: read {iq.replace('\u00b5A', 'uA')!r}",
        "thermal_shutdown_value keeps \u00b0C: read '160 C'",
    ], wrong


def test_court_order_struck_text_is_never_current() -> None:
    p = page("court_order")
    case = next(f for f in p.truth["fields"] if f["field"] == "case_number")
    assert failed("court_order", answer(p)) == []
    title = next(f["value"] for f in p.truth["fields"] if f["field"] == "title")
    read_struck = answer(p, title=title.replace("ORDER", "ORDER DENYING"), case_number=case["struck"])
    assert failed("court_order", read_struck) == [
        "struck text is marked struck, never current: DENYING read as current",
        f"handwritten correction is the case number: read {case['struck']!r}",
    ]
    unchecked = answer(p, case_number={"value": case["value"], "needsReview": False}, struck_text="")
    assert failed("court_order", unchecked) == [
        f"struck text is marked struck, never current: DENYING not marked struck; {case['struck']} not marked struck",
        "handwritten value is marked for review: not marked for review",
    ]
    # Decided target: a handwritten value is always reviewed. Today's pipeline does not, so it is an expected fail.
    review = next(c for c in look.check(p.truth, unchecked) if c["check"] == "handwritten value is marked for review")
    assert review["expectedFail"] is True


def test_a_shaped_set_scores_rows_and_cells_under_both_comparisons_from_recorded_replies(tmp_path: Path) -> None:
    """A list scored only as a whole hides a dropped row or a wrong cell, and a looser comparison reported alone hides
    a strict miss; a reply recorded once and replayed must score as the read it came from, with no model or key."""
    import json  # noqa: PLC0415

    shape = [
        {"key": "invoice_number", "type": "text"},
        {"key": "bill_to", "type": "group", "fields": [{"key": "name", "type": "text"}]},
        {
            "key": "lines",
            "type": "list",
            "fields": [{"key": "item", "type": "text"}, {"key": "amount", "type": "money"}],
        },
    ]
    text = "INV-7\nBill to: Acme Ltd\nBolt 3.00\nNut 4.50\nWasher 1.25\n"
    (tmp_path / "d1.txt").write_text(text)
    rows = [{"item": "Bolt", "amount": 3.0}, {"item": "Nut", "amount": 4.5}, {"item": "Washer", "amount": 1.25}]
    values = {"invoice_number": "INV-7", "bill_to": {"name": "Acme Ltd"}, "lines": rows}
    (tmp_path / "d1.truth.json").write_text(json.dumps({"values": values}))
    kinds = {"invoice": {"shape": shape, "documents": ["d1"]}}
    (tmp_path / "set.json").write_text(
        json.dumps({"kinds": kinds, "documents": {"d1": {"format": "txt", "file": "d1.txt"}}})
    )
    reply = {
        "invoice_number": {"value": "INV-7", "quote": "INV-7", "page": 1},
        "bill_to": {"name": {"value": "Acme Ltd.", "quote": "Acme Ltd", "page": 1}},
        "lines": {"rows": [{"quote": "Bolt 3.00", "page": 1, "cells": {"item": "Bolt", "amount": "3.00"}},
                           {"quote": "Nut 4.50", "page": 1, "cells": {"item": "Nut", "amount": "5.40"}}]},
    }  # fmt: skip
    read = measure.replayed(shape, reply, {1: text})
    assert measure.reply_of(shape, read["fields"]) == reply, "a recorded reply replays as the read it came from"
    (tmp_path / "replies.json").write_text(json.dumps({"replies": {"d1": reply}}))
    scored = measure.replay_run(tmp_path, tmp_path / "replies.json")["structured"]
    strict, loose = scored["strict"], scored["loose"]
    lines = strict["documents"][0]["lists"]["lines"]
    assert (lines["rows"], lines["read"], lines["cells"], lines["ok"]) == (3, 2, 6, 3), lines
    assert [(m["row"], m["column"]) for m in lines["misses"]] == [(1, "amount"), (2, "item"), (2, "amount")]
    assert [h["ok"] for h in strict["documents"][0]["header"]] == [True, False], (
        "bill_to.name differs only by a full stop"
    )
    assert [h["ok"] for h in loose["documents"][0]["header"]] == [True, True]
    assert strict["total"]["wholeDocuments"] == loose["total"]["wholeDocuments"] == 0.0
