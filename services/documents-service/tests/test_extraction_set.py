"""The short-document extraction test set (scripts/make_extraction_set.py), by failure mode: a committed answer key
that no longer matches what the generator draws, or a value it records that is not printed on the page it names (1); a
rebuild that changes the files, so two measurements read different documents, or a seed that changes nothing (2); a
page without the synthetic banner, or a name, ID number or phone number that could belong to someone real (3)."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import re
import sys
from pathlib import Path
from typing import Any

import pdfplumber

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
