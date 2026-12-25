# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1015 an HTML table with merged cells answers with the right column, api layer:
docs/usecases/kb-service/an-html-table-with-merged-cells.md. Two HTML files in a file source with cleaning on (page
furniture removed, main content only), read by the run's own kb-service, files-service and documents-service; no model
is called."""

from __future__ import annotations

from html_pages import chunks, file_source, knowledge, search
from usecase_harness import check, finish

# North is one cell over two rows (rowspan); the Family plan's fee is one cell over two columns (colspan).
FEES = """<html><head><title>Membership fees</title></head><body><main>
<h1>Membership fees</h1>
<p>Northgate Clinics offers three membership plans.</p>
<table>
<tr><th>Plan</th><th>Region</th><th>Monthly fee</th><th>Joining fee</th></tr>
<tr><td>Basic</td><td rowspan="2">North</td><td>9 dollars</td><td>25 dollars</td></tr>
<tr><td>Plus</td><td>19 dollars</td><td>40 dollars</td></tr>
<tr><td>Family</td><td>South</td><td colspan="2">32 dollars, joining included</td></tr>
</table></main></body></html>"""

# A table used for page layout, holding a paragraph and the real table.
OPENING = """<html><head><title>Opening times</title></head><body><main>
<h1>Opening times</h1>
<table class="layout"><tr><td>
<p>Each Northgate clinic keeps its own opening times.</p>
<table><tr><th>Clinic</th><th>Opens</th><th>Closes</th></tr>
<tr><td>Millbrook</td><td>7 am</td><td>6 pm</td></tr>
<tr><td>Ashdown</td><td>8 am</td><td>9 pm</td></tr></table>
</td></tr></table></main></body></html>"""

HEADER = ["Plan", "Region", "Monthly fee", "Joining fee"]


def row(text: str, first: str) -> dict[str, str]:
    """The indexed table row whose first cell is `first`, as header to cell: a table is indexed one line a row, its
    cells joined by " | " under a header line."""
    lines = [[cell.strip() for cell in line.split("|")] for line in text.splitlines() if "|" in line]
    header = next((cells for cells in lines if cells[0] == HEADER[0]), [])
    cells = next((cells for cells in lines if cells[0] == first), [])
    return dict(zip(header, cells, strict=False))


def main() -> None:
    with knowledge("uc-1015") as k:
        base, taken = file_source(k, "Memberships", {"membership-fees.html": FEES, "opening-times.html": OPENING})
        fees, opening = taken.get("membership-fees.html") or {}, taken.get("opening-times.html") or {}
        check(
            "1 both pages are indexed",
            (fees.get("status"), opening.get("status")) == ("indexed", "indexed"),
            {name: (item.get("status"), item.get("error")) for name, item in taken.items()},
        )

        indexed = "\n".join(chunks(k, fees))
        basic, plus, family = row(indexed, "Basic"), row(indexed, "Plus"), row(indexed, "Family")
        check(
            "2 the row under a cell merged down keeps its columns: Plus is North, 19 dollars a month, 40 to join",
            (plus.get("Region"), plus.get("Monthly fee"), plus.get("Joining fee"))
            == ("North", "19 dollars", "40 dollars")
            and (basic.get("Region"), basic.get("Monthly fee")) == ("North", "9 dollars"),
            {"Basic": basic, "Plus": plus, "indexed": indexed},
        )
        check(
            "3 a cell merged across two columns is read once, under the first of them",
            (family.get("Region"), family.get("Monthly fee")) == ("South", "32 dollars, joining included")
            and indexed.count("32 dollars, joining included") == 1,
            {"Family": family, "indexed": indexed},
        )
        found = search(k, base, "What is the monthly fee for the Plus plan?")
        answer = next((p for p in found if p.get("itemId") == fees.get("id")), {})
        cited = row(answer.get("text", ""), "Plus")
        check(
            "4 a search for a plan returns its row with the fee under Monthly fee",
            (cited.get("Monthly fee"), cited.get("Region")) == ("19 dollars", "North"),
            [(p.get("itemId"), p["text"][:200]) for p in found],
        )

        times = "\n".join(chunks(k, opening))
        once = [
            "Each Northgate clinic keeps its own opening times.",
            "Millbrook | 7 am | 6 pm",
            "Ashdown | 8 am | 9 pm",
        ]
        check(
            "5 a table inside a layout table is indexed once",
            [times.count(text) for text in once] == [1, 1, 1] and times.count("Millbrook") == 1,
            times,
        )
    finish()


if __name__ == "__main__":
    main()
