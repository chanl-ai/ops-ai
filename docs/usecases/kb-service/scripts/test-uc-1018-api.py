# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1018 a numbered procedure answers with its step numbers, api layer:
docs/usecases/kb-service/a-numbered-procedure-answers-with-its.md. An HTML file in a file source with cleaning on (page
furniture removed, main content only), read by the run's own kb-service, files-service and documents-service; no model
is called."""

from __future__ import annotations

from html_pages import chunks, file_source, knowledge, search
from usecase_harness import check, finish

# Three numbered steps, the second with two sub-items, then a bullet that holds a small table.
COLLECTION = """<html><head><title>Book a pallet collection</title></head><body><main>
<h1>Book a pallet collection</h1>
<p>Kestrel Freight collects pallets from a depot on the next working day.</p>
<ol>
<li>Weigh each pallet and write the weight on its label.</li>
<li>Choose a collection window:
<ul><li>Morning, from 7 am to noon.</li><li>Afternoon, from noon to 5 pm.</li></ul></li>
<li>Print the collection note and hand it to the driver.</li>
</ol>
<h2>Size limits</h2>
<ul><li>A pallet over its limit is not collected:
<table><tr><th>Pallet type</th><th>Maximum weight</th></tr>
<tr><td>Standard</td><td>900 kilograms</td></tr>
<tr><td>Half</td><td>450 kilograms</td></tr></table></li></ul>
</main></body></html>"""

STEPS = [
    "1. Weigh each pallet and write the weight on its label.",
    "2. Choose a collection window:",
    "3. Print the collection note and hand it to the driver.",
]
SUB_ITEMS = ["- Morning, from 7 am to noon.", "- Afternoon, from noon to 5 pm."]


def main() -> None:
    with knowledge("uc-1018") as k:
        base, taken = file_source(k, "Depot procedures", {"book-a-pallet-collection.html": COLLECTION})
        page = taken.get("book-a-pallet-collection.html") or {}
        check("1 the page is indexed", page.get("status") == "indexed", (page.get("status"), page.get("error")))

        indexed = "\n".join(chunks(k, page))
        lines = [line.strip() for line in indexed.splitlines()]
        at = [lines.index(step) if step in lines else -1 for step in STEPS]
        check(
            "2 each step is indexed with its number, in order",
            -1 not in at and at == sorted(at),
            {"missing": [step for step in STEPS if step not in lines], "indexed": indexed},
        )
        subs = [lines.index(item) if item in lines else -1 for item in SUB_ITEMS]
        check(
            "3 the sub-items of step 2 are indexed with their markers, between steps 2 and 3",
            -1 not in at and -1 not in subs and all(at[1] < sub < at[2] for sub in subs),
            {"steps": at, "sub-items": subs, "indexed": indexed},
        )
        check(
            "4 a table inside a list item is indexed with its header and cells",
            "Pallet type | Maximum weight" in lines and "Standard | 900 kilograms" in lines,
            indexed,
        )
        found = search(k, base, "What do I hand to the driver?")
        check(
            "5 a search for a step returns the passage with the step's number",
            any(STEPS[2] in p["text"] and p.get("itemId") == page.get("id") for p in found),
            [(p.get("itemId"), p["text"][:200]) for p in found],
        )
    finish()


if __name__ == "__main__":
    main()
