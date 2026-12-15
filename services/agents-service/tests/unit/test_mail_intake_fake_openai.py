"""The mail-intake fake model (uc-223) against the two files it must tell apart: the CSV the use case mails and the
notice PDF. Each is the text a read hands the model, and the rule that answers it must be the one written for it."""

from __future__ import annotations

import ast
import importlib.util
import io
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pdfplumber

ROOT = Path(__file__).resolve().parents[4]
RULES = ROOT / "services" / "agents-service" / "tests" / "fixtures" / "mail-intake-fake-openai"
USE_CASE = ROOT / "docs" / "usecases" / "agents-service" / "scripts" / "test-uc-223-api.py"
NOTICE = ROOT / "services" / "agents-service" / "tests" / "fixtures" / "mailbox" / "levy_notice.pdf"
FAKE_OPENAI = ROOT / "services" / "models-service" / "scripts" / "fake_openai" / "app.py"
# The structured read offers its answer tool, as the extractor does.
OFFERED = [{"type": "function", "function": {"name": "final_result"}}]


def fake_openai() -> ModuleType:
    """The fake's app module, loaded from models-service's scripts: it is a script folder, not a package."""
    spec = importlib.util.spec_from_file_location("fake_openai_app", FAKE_OPENAI)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Dataclasses resolve their module through sys.modules; a module loaded from a path is not there by itself.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def mailed_csv() -> str:
    """The CSV uc-223 mails, read from the use case's own constant so the two cannot drift. documents-service hands a
    .csv to the model as it is (markdown.py `native`), so these bytes are the model's prompt."""
    for node in ast.parse(USE_CASE.read_text()).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "CSV" for t in node.targets):
            return bytes(ast.literal_eval(node.value)).decode("utf-8")
    raise AssertionError(f"{USE_CASE.name} no longer holds a CSV constant")


def notice_text() -> str:
    with pdfplumber.open(io.BytesIO(NOTICE.read_bytes())) as pdf:
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


async def records_read_from(text: str) -> list[dict[str, Any]]:
    mod = fake_openai()
    body = {"messages": [{"role": "user", "content": text}], "tools": OFFERED}
    done = await mod.answer(mod.load_script(RULES), "default", body)
    assert done.tool_calls, f"no rule answered this text, so the read ends reply_empty: {done.text!r}"
    return json.loads(done.tool_calls[0]["function"]["arguments"])["records"]


async def test_the_csv_the_use_case_mails_is_read_into_its_one_record() -> None:
    records = await records_read_from(mailed_csv())
    assert [(r["name"]["value"], r["case_no"]["value"]) for r in records] == [("Priya Natarajan", "ON-2026-CSV-0001")]


async def test_the_notice_pdf_is_still_read_into_its_three_debtors() -> None:
    records = await records_read_from(notice_text())
    assert [r["name"]["value"] for r in records] == ["Marcus Bell", "Priya Natarajan", "Jordan Whitfield"]
