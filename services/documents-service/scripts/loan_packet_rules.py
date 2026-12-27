"""The demo fake OpenAI's rules for the generated loan packet (services/documents-service/scripts/make_loan_packet.py).

The packet's pages and truth come from the generator, and so do these rules: a split of the packet is answered with
the truth's documents (pages, team type and the title line as the quote), and each document's read with its type's
`<type>_ref` field, so the rules cannot drift from the packet. Every rule is keyed on the packet's fax header
(`FROM: Harborline Community Bank LOAN OPS FAX 503-555-0170 PAGE 0NN`), which no other document in the demo carries, so
no other use case's prompt can reach them. One more split rule answers the same packet with a routing sheet of no known
type on its end (uc-998); `read_answers` and uc-997 hold to the loan packet without it.

script.json holds the generated rules, committed. `--write` is run by hand after the packet changes and is the only
place that writes the file; uc-997 only compares (`drift`), because a use case run must not change repo files.

    .venv/bin/python -I services/documents-service/scripts/loan_packet_rules.py --check
    .venv/bin/python -I services/documents-service/scripts/loan_packet_rules.py --write

--check exits 1 when script.json differs from the generated rules; --write puts them into script.json.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any, cast

from ops_extract.layout import build_layout, page_text

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "services" / "models-service" / "seed" / "demo-fake-openai" / "script.json"
PACKET = ROOT / "services" / "documents-service" / "scripts" / "make_loan_packet.py"
# A team type id is three or more characters; the packet's two-character "w2" is the team's "w2_form".
TEAM_TYPE = {"w2": "w2_form"}

Rule = dict[str, Any]
# The line documents-service puts before a page's text when the vision model did not read it
# ("<!-- read: text layer -->").
MARKER = r"(?:<!-- read: [a-z ]+ -->\n)?"


def literal(text: str) -> str:
    """The text as a regular expression that matches itself; unlike re.escape it leaves spaces and hyphens readable."""
    return re.sub(r"([.^$*+?{}\[\]\\|()])", r"\\\1", text)


def built_packet(*, cover: bool = False) -> Any:
    spec = importlib.util.spec_from_file_location("make_loan_packet", PACKET)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["make_loan_packet"] = module
    spec.loader.exec_module(module)
    return module.build(small=True, cover=cover)


def page_lines(built: Any) -> tuple[dict[int, str], dict[int, str]]:
    """Each page's fax header line and, below it, its title line (the line the first page of a document opens with)."""
    pages = page_text(build_layout(built.pdf, filename="loan-packet.pdf", ocr=False)).texts
    # Page text is "<fax header>\n<title>\n...".
    return {n: pages[n].splitlines()[0] for n in pages}, {n: pages[n].splitlines()[1] for n in pages}


def split_rule(built: Any) -> Rule:
    """The split's answer: the truth's documents, each with its pages, its team type (`unknown` for a page of none) and
    its title line as the quote. It is keyed on the page count and the first and last page's fax header."""
    header, title = page_lines(built)
    last = max(header)
    return {
        "when": (
            f"^Document types:[\\s\\S]*\\n\\nPages \\({last}\\):\\nPage 1:\\n{literal(header[1])}\\n"
            f"[\\s\\S]*\\nPage {last}:\\n{literal(header[last])}\\n"
        ),
        "tool": "final_result",
        "arguments": {
            "segments": [
                {
                    "typeId": TEAM_TYPE.get(d["type"], d["type"]),
                    "pages": list(range(d["pages"][0], d["pages"][1] + 1)),
                    "quote": title[d["pages"][0]],
                }
                for d in built.truth["documents"]
            ]
        },
    }


def cover_split_rule() -> Rule:
    """The split's answer for the packet that ends with a routing sheet of no known type (uc-998). It has one more page
    than the loan packet, so no read or split of the loan packet matches it, and its documents are read by the same
    rules as the loan packet's."""
    return split_rule(built_packet(cover=True))


def generated() -> list[Rule]:
    return [*rules(), cover_split_rule()]


def rules() -> list[Rule]:
    """One rule for the split, then one per document for its read, from the packet's truth and page text."""
    built = built_packet()
    header, title = page_lines(built)
    split = split_rule(built)
    reads: list[Rule] = []
    for d in built.truth["documents"]:
        kind = TEAM_TYPE.get(d["type"], d["type"])
        at = d["pages"][0]
        reads.append(
            {
                # The read's first page is the document's first page, also after a move gives it another page. A page
                # the vision model did not transcribe opens with a marker line (markdown.TEXT_LAYER) before its text.
                "when": (
                    f"^Fields:\\n- {kind}_ref \\([\\s\\S]*\\n\\nDocument:\\nPage {at}:\\n"
                    f"{MARKER}{literal(header[at])}\\n"
                ),
                "tool": "final_result",
                "arguments": {f"{kind}_ref": {"value": title[at], "quote": title[at], "page": at}},
            }
        )
    return [split, *reads]


def read_answers() -> dict[int, tuple[str, str]]:
    """What the scripted model reads from each document: its first page to the team type id and the value it puts in
    that type's `<type>_ref` field, taken from the generated rules so a use case checks the answers the model gives."""
    answers: dict[int, tuple[str, str]] = {}
    for rule in rules()[1:]:
        (field, answer), *_ = rule["arguments"].items()
        answers[answer["page"]] = (field.removesuffix("_ref"), answer["value"])
    return answers


def lines_of(generated: list[Rule]) -> list[str]:
    """Each rule on one line, the way script.json holds them."""
    return [f"  {json.dumps(r, ensure_ascii=False)}," for r in generated]


def drift() -> str | None:
    """Why script.json does not hold the generated rules, or None when it does."""
    wanted = generated()
    # The fake fills `{name}` in every string of a rule's arguments; a brace in a quote would be read as a capture.
    if bad := [s for r in wanted for s in strings(r["arguments"]) if "{" in s or "}" in s]:
        return f"a generated answer holds a brace: {bad[0][:120]}"
    held = [r for r in json.loads(SCRIPT.read_text(encoding="utf-8"))["rules"] if is_loan_packet_rule(r)]
    if held != wanted:
        return (
            f"{SCRIPT.relative_to(ROOT)} holds {len(held)} loan packet rules that differ from the {len(wanted)} the"
            f" packet generates; run {Path(__file__).resolve().relative_to(ROOT)} --write and commit the result"
        )
    return None


def strings(value: object) -> list[str]:
    """Every string a JSON value holds, at any depth."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        items = cast("list[object]", value)
        return [s for v in items for s in strings(v)]
    if isinstance(value, dict):
        values = cast("dict[str, object]", value).values()
        return [s for v in values for s in strings(v)]
    return []


def parsed(line: str) -> Rule | None:
    """The rule a script.json line holds on its own, or None for any other line."""
    if not line.startswith("  {"):
        return None
    try:
        return json.loads(line.strip().rstrip(","))
    except ValueError:
        return None


def is_loan_packet_rule(rule: Rule) -> bool:
    return "LOAN OPS FAX" in str(rule.get("when", ""))


def write() -> None:
    """Replaces the loan packet rules in script.json, or puts them before the first document rule; every other line
    stays as it is."""
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    # A few rules span several lines; only a rule held on one line is read here, and those are all that is replaced.
    one_line = {i: r for i, ln in enumerate(lines) if (r := parsed(ln)) is not None}
    ours = [i for i, r in one_line.items() if is_loan_packet_rule(r)]
    if ours:
        at = ours[0]
        lines = [ln for i, ln in enumerate(lines) if i not in ours]
    else:
        at = next(i for i, r in one_line.items() if str(r.get("when", "")).startswith("Document types:"))
    lines[at:at] = lines_of(generated())
    SCRIPT.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "--check"
    if mode == "--write":
        write()
    if problem := drift():
        sys.exit(f"loan_packet_rules: {problem}")
    print("loan_packet_rules: script.json holds the generated rules")
