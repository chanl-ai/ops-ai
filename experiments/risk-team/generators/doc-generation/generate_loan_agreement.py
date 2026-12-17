"""Loan record (JSON) + Word template -> .docx, plus a PDF copy when a LibreOffice is available.

    python generate_loan_agreement.py loan.json [--standard-terms | --no-standard-terms] [--pdf] [--out out]

Exit 0 and the file paths on success. Exit 2 and every problem on stderr, with no file written, when the record or
template has a missing or bad field."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from docx import Document

from docfill import FillError, fill_document, to_pdf

HERE = Path(__file__).parent


def build(record: dict, template: Path, standard_terms: bool | None) -> tuple[Document, str]:
    data = json.loads(json.dumps(record))  # never mutate the caller's record
    opts = data.setdefault("options", {})
    if standard_terms is not None:
        opts["standard_terms"] = standard_terms
    opts.setdefault("standard_terms", False)  # off unless asked: 40 clauses must be a decision, not a default
    number = str(data.get("loan", {}).get("number", ""))
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", number):
        raise FillError([f"bad value: loan.number: {number!r} must be 1-40 letters, digits, dot, dash or underscore"])
    doc = Document(template)
    fill_document(doc, data)
    return doc, number


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("record", type=Path)
    ap.add_argument("--template", type=Path, default=HERE / "templates" / "loan-agreement.docx")
    ap.add_argument("--out", type=Path, default=HERE / "out")
    ap.add_argument("--standard-terms", action=argparse.BooleanOptionalAction, default=None)
    ap.add_argument("--pdf", action="store_true")
    a = ap.parse_args(argv)
    try:
        record = json.loads(a.record.read_text())
        doc, number = build(record, a.template, a.standard_terms)
    except json.JSONDecodeError as e:
        print(f"record is not valid JSON: {e}", file=sys.stderr)
        return 2
    except FillError as e:
        print(f"not written: {len(e.problems)} problem(s)", file=sys.stderr)
        for p in e.problems:
            print(f"  {p}", file=sys.stderr)
        return 2
    a.out.mkdir(parents=True, exist_ok=True)
    path = a.out / f"loan-agreement-{number}.docx"
    doc.save(path)
    print(path)
    if a.pdf:
        pdf = to_pdf(path)
        print(pdf if pdf else "pdf skipped: no soffice on PATH and no converter image (docker)", file=sys.stderr if not pdf else sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
