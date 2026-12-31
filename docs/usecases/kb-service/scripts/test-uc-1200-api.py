# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1200 twelve awkward documents keep their text, api layer:
docs/usecases/knowledge/twelve-awkward-documents-keep-their-text.md. Eleven files in a file source created with no
cleaning choices, so it cleans as any new source does, and one item pushed to a push source, read by the run's own
kb-service, files-service and documents-service; no model is called."""

from __future__ import annotations

from typing import Any

import httpx
from html_pages import default_source, knowledge, pushed_item
from usecase_harness import check, data, finish

# The whole body sits inside one form, as a page built by a form framework does.
WARDS = """<html><head><title>Visiting the wards</title></head><body><form id="page" method="post" action="/visiting">
<input type="hidden" name="state" value="a81c">
<h1>Visiting the wards</h1>
<p>Wards are open to visitors from 2 pm to 8 pm every day.</p>
<p>Two visitors may sit with a patient at one time.</p>
</form></body></html>"""

# Three paragraphs of rates in the body and one short article of news beside them.
RATES = """<html><head><title>Savings rates</title></head><body>
<h1>Savings rates</h1>
<p>The easy access account pays 3.1 percent a year on any balance.</p>
<p>The one year fixed account pays 4.4 percent a year on balances over 1,000 dollars.</p>
<p>Interest is paid on the last working day of each month.</p>
<article><h2>News</h2><p>The Quay Street branch reopens in March.</p></article>
</body></html>"""

# Europe is one header cell over Road and Air (colspan); Pallet is one cell over two rows (rowspan).
TARIFF = """<html><head><title>Freight tariff</title></head><body><main>
<h1>Freight tariff</h1>
<p>Prices are for one item sent within Europe.</p>
<table>
<tr><th rowspan="2">Item</th><th rowspan="2">Size</th><th colspan="2">Europe</th></tr>
<tr><th>Road</th><th>Air</th></tr>
<tr><td rowspan="2">Pallet</td><td>Standard</td><td>40 dollars</td><td>90 dollars</td></tr>
<tr><td>Half</td><td>25 dollars</td><td>60 dollars</td></tr>
</table></main></body></html>"""
PRICES = {"Standard": ("40 dollars", "90 dollars"), "Half": ("25 dollars", "60 dollars")}

# Three numbered steps, the second with two sub-items.
STEPS = """<html><head><title>Set up the card reader</title></head><body><main>
<h1>Set up the card reader</h1>
<ol>
<li>Unpack the reader and its stand.</li>
<li>Connect the reader to the till:
<ul><li>Use the grey cable for a wired till.</li><li>Hold the pairing button for a wireless till.</li></ul></li>
<li>Print a test receipt.</li>
</ol></main></body></html>"""
IN_ORDER = [
    "1. Unpack the reader and its stand.",
    "2. Connect the reader to the till:",
    "- Use the grey cable for a wired till.",
    "- Hold the pairing button for a wireless till.",
    "3. Print a test receipt.",
]

# A sentence that starts like a copyright line, and a copyright line.
FEE_SENTENCE = "Copyright fees are 40 dollars a page."
FEE_FOOTER = "Copyright 2026 Example Bank"
FEES = f"Copy requests\n\nA branch copies a statement on request.\n\n{FEE_SENTENCE}\n\n{FEE_FOOTER}\n"

LIMIT_SENTENCE = "Approve when rate < 5 and term > 3."
LIMITS = f"Lending limits\n\n{LIMIT_SENTENCE}\n\nRefer every other request to the credit desk.\n"

# The content is a section whose class name holds the word banner.
NOTICE = """<html><head><title>Late payments</title></head><body><main>
<h1>Late payments</h1>
<section class="fee-banner"><h2>Late fee</h2><p>The late fee is 25 dollars.</p></section>
</main></body></html>"""

# A heading underlined with equals signs, a nested list and a fenced code block whose first line starts with a hash.
HEADING = "Restart the queue"
CODE_LINE = "# not a heading"
RUNBOOK = f"""{HEADING}
=================

Restart the queue when its backlog passes one thousand messages.

- Stop the workers
  - Wait for running jobs to end
- Start the workers

```
{CODE_LINE}
queue restart --drain
```
"""

FAQ = """<html><head><title>Account questions</title></head><body><main>
<h1>Account questions</h1>
<details><summary>How do I close an account?</summary><p>Visit a branch.</p></details>
</main></body></html>"""

CAFE = "Café visits cost 12 €."
MENU = f"Staff canteen\n\n{CAFE}\n\nThe canteen is open on working days.\n"

ONLY_MENU = """<html><head><title>Site menu</title></head><body>
<nav><a href="/">Home</a> <a href="/rates">Rates</a> <a href="/branches">Branches</a> <a href="/contact">Contact</a></nav>
</body></html>"""

FILES: dict[str, tuple[bytes, str]] = {
    "wards.html": (WARDS.encode(), "text/html"),
    "rates.html": (RATES.encode(), "text/html"),
    "tariff.html": (TARIFF.encode(), "text/html"),
    "steps.html": (STEPS.encode(), "text/html"),
    "fees.txt": (FEES.encode(), "text/plain"),
    "limits.txt": (LIMITS.encode(), "text/plain"),
    "notice.html": (NOTICE.encode(), "text/html"),
    "runbook.md": (RUNBOOK.encode(), "text/markdown"),
    "faq.html": (FAQ.encode(), "text/html"),
    "menu.txt": (MENU.encode("cp1252"), "text/plain"),
    "only-menu.html": (ONLY_MENU.encode(), "text/html"),
}
PUSHED = {"name": "a1", "title": "Branch hours", "text": "Open 9 to 5."}


class Read:
    """What a person reads of one document: the text read from its file (`GET /v1/items/{id}/text`, every page) and
    the pieces indexed from it (`GET /v1/items/{id}/chunks`). A document that failed, or a route that refuses, reads
    as empty, so its check fails on its own and the others still run."""

    def __init__(self, k: httpx.Client, item: dict[str, Any]) -> None:
        self.status, self.error = item.get("status"), item.get("error")
        self.blocks: list[dict[str, Any]] = []
        self.headings: list[str] = []
        self.pieces: list[dict[str, Any]] = []
        if not item.get("id") or self.status != "indexed":
            return
        sections = self._sections(k, item["id"])
        self.blocks = [b for s in sections for b in s.get("blocks") or []]
        self.headings = [h for s in sections for h in s.get("headingPath") or []]
        got = k.get(f"/v1/items/{item['id']}/chunks", params={"pageSize": 50})
        self.pieces = (data(got) or {}).get("data") or [] if got.status_code == 200 else []

    @staticmethod
    def _sections(k: httpx.Client, item_id: str) -> list[dict[str, Any]]:
        got = k.get(f"/v1/items/{item_id}/text")
        first = (data(got) or {}) if got.status_code == 200 else {}
        sections = list(first.get("sections") or [])
        for number in range(2, len(first.get("pages") or []) + 1):
            more = k.get(f"/v1/items/{item_id}/text", params={"page": number})
            sections += (data(more) or {}).get("sections") or [] if more.status_code == 200 else []
        return sections

    @property
    def text(self) -> str:
        return "\n".join(b.get("text") or "" for b in self.blocks)

    @property
    def indexed(self) -> str:
        return "\n".join(p.get("text") or "" for p in self.pieces)

    def has(self, *wanted: str) -> bool:
        """Each of `wanted` is in the text read from the file and in the pieces indexed from it."""
        return all(w in self.text and w in self.indexed for w in wanted)

    def lacks(self, unwanted: str) -> bool:
        """The document was read, and `unwanted` is in neither its text nor its pieces."""
        return bool(self.blocks) and bool(self.pieces) and unwanted not in self.text and unwanted not in self.indexed

    def table_rows(self) -> list[list[str]]:
        """The rows of the tables in the text: a table is one line a row, its cells joined by " | "."""
        tables = [b.get("text") or "" for b in self.blocks if b.get("kind") == "table"]
        return [[c.strip() for c in line.split("|")] for t in tables for line in t.splitlines() if "|" in line]

    def seen(self) -> dict[str, Any]:
        return {"status": self.status, "error": self.error, "text": self.text, "indexed": self.indexed}


def priced_right(rows: list[list[str]]) -> bool:
    """Each size's road price is in the column headed Road and its air price in the column headed Air, in a row that
    begins with Pallet."""
    header = next((r for r in rows if "Road" in r and "Air" in r), None)
    if header is None:
        return False
    road, air = header.index("Road"), header.index("Air")
    for size, prices in PRICES.items():
        row = next((r for r in rows if size in r), [])
        if len(row) <= max(road, air) or (row[0], row[road], row[air]) != ("Pallet", *prices):
            return False
    return True


def in_order(text: str, wanted: list[str]) -> bool:
    lines = [line.strip() for line in text.splitlines()]
    at = [lines.index(w) if w in lines else -1 for w in wanted]
    return -1 not in at and at == sorted(at)


def main() -> None:
    with knowledge("uc-1200") as k:
        base_id, taken = default_source(k, "Awkward documents", FILES)
        doc = {name: Read(k, taken.get(name) or {}) for name in FILES}

        wards = doc["wards.html"]
        check(
            "1 a page whose whole body is one form keeps its sentence",
            wards.has("Wards are open to visitors from 2 pm to 8 pm every day."),
            wards.seen(),
        )
        rates = doc["rates.html"]
        check(
            "2 a page with a small article of news keeps the rates in its body",
            rates.has("3.1 percent", "4.4 percent", "last working day"),
            rates.seen(),
        )
        tariff = doc["tariff.html"]
        check(
            "3 a table with a header merged across and a cell merged down keeps each price under its own column",
            priced_right(tariff.table_rows()),
            {"rows": tariff.table_rows(), **tariff.seen()},
        )
        steps = doc["steps.html"]
        check(
            "4 a numbered list keeps its numbers and its nested markers, in order",
            in_order(steps.text, IN_ORDER) and in_order(steps.indexed, IN_ORDER),
            steps.seen(),
        )
        fees = doc["fees.txt"]
        check(
            "5 a sentence that starts with Copyright is kept and the copyright line is dropped",
            fees.has(FEE_SENTENCE) and fees.lacks(FEE_FOOTER),
            fees.seen(),
        )
        limits = doc["limits.txt"]
        check("6 a sentence with < and > in a text file is whole", limits.has(LIMIT_SENTENCE), limits.seen())
        notice = doc["notice.html"]
        check(
            "7 a section whose class name holds banner keeps its sentence",
            notice.has("The late fee is 25 dollars."),
            notice.seen(),
        )
        runbook = doc["runbook.md"]
        places = runbook.headings + [str(p.get("location") or "") for p in runbook.pieces]
        check(
            "8 an underlined Markdown heading is a heading and a hash line in a code block is text",
            HEADING in runbook.headings
            and runbook.has(CODE_LINE)
            and not any("not a heading" in place for place in places),
            {"headings": runbook.headings, "places": places, **runbook.seen()},
        )
        faq = doc["faq.html"]
        check(
            "9 a folded question keeps its question and its answer",
            faq.has("How do I close an account?", "Visit a branch."),
            faq.seen(),
        )
        menu = doc["menu.txt"]
        check("10 a Windows-1252 text file keeps its accent and its euro sign", menu.has(CAFE), menu.seen())

        only_menu = taken.get("only-menu.html") or {}
        said = str(only_menu.get("error") or "")
        check(
            "11 a page that is only a menu is failed, saying cleaning removed all of its text",
            only_menu.get("status") == "failed" and "Cleaning removed" in said,
            {"status": only_menu.get("status"), "error": said},
        )

        sent, pushed = pushed_item(k, base_id, "Branch feed", PUSHED)
        shown = k.get(f"/v1/items/{pushed.get('id')}")
        title = (data(shown) or {}).get("title") if shown.status_code == 200 else None
        check(
            "12 a pushed item keeps the title it was sent with",
            pushed.get("title") == PUSHED["title"] and title == PUSHED["title"],
            {"push": sent.text[:300], "title": title},
        )
    finish()


if __name__ == "__main__":
    main()
