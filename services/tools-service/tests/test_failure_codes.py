"""Every code a failed tool call can carry has words. A code raised here or in the plugin kit with no entry in
agents-service's table reaches the model only as "the call failed", with no next step for the person."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SOURCES = (ROOT / "services/tools-service/src/ops_tools", ROOT / "packages/ops_plugin_sdk/src/ops_plugin_sdk")
# agents-service's list of the codes that have words; its own check holds it equal to the table.
WORDED = ROOT / "services/agents-service/failure-codes.json"
# In capitals too, but no code: a system setting and a name a module exports.
NOT_CODES = {"SC_PAGE_SIZE", "SIGNED_HEADERS"}
# Only the answer to an MCP client that lists or reads prompts, or to a sync that fetches a source's file (POST
# /v1/calls/stream). No agent's call does either.
NO_AGENTS_CALL = {"SKILLS_UNREADABLE", "NOT_A_SOURCE_FETCH"}


def codes_in(source: str) -> set[str]:
    """The codes a module writes: text in capitals joined by underscores, and what a class sets as its `code`. A
    refusal in small letters carries its reason in plain words, which the model reads as it is."""
    texts = {n.value for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    joined = {t for t in texts if re.fullmatch(r"[A-Z][A-Z0-9]*(_[A-Z0-9]+)+", t)}
    return joined | set(re.findall(r'^    code = "([A-Z_]+)"$', source, re.MULTILINE))


def test_every_code_a_call_can_fail_with_has_words() -> None:
    raised = {c for src in SOURCES for path in src.rglob("*.py") for c in codes_in(path.read_text(encoding="utf-8"))}
    assert {"RATE_LIMITED", "TIMEOUT"} <= raised, "the codes are read from the source"
    unworded = raised - set(json.loads(WORDED.read_text(encoding="utf-8"))) - NOT_CODES - NO_AGENTS_CALL
    assert not unworded, f"no words in agents-service's error_words.WORDS for {sorted(unworded)}"
