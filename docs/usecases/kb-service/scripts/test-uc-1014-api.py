# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1014 a page with a small article keeps its body text, api layer:
docs/usecases/kb-service/a-page-with-a-small-article.md. An HTML file in a file source with cleaning on (page furniture
removed, main content only), read by the run's own kb-service, files-service and documents-service; no model is
called."""

from __future__ import annotations

from html_pages import chunks, file_source, knowledge, search
from usecase_harness import check, finish

# No <main>: the page's text is three paragraphs in the body, and a short news teaser is its only <article>.
RATES = """<html><head><title>Savings rates</title></head><body>
<h1>Savings rates</h1>
<p>The Everyday Saver account pays 2.1 percent interest on balances up to ten thousand dollars.</p>
<p>The Fixed Term account pays 3.4 percent when the money stays for twelve months.</p>
<p>Interest on both accounts is paid on the first working day of each month.</p>
<article class="teaser"><h2>Branch news</h2><p>The Quay Street branch reopens in March.</p></article>
</body></html>"""

BODY = [
    "Everyday Saver account pays 2.1 percent interest",
    "Fixed Term account pays 3.4 percent",
    "paid on the first working day of each month",
]


def main() -> None:
    with knowledge("uc-1014") as k:
        base, taken = file_source(k, "Savings", {"savings-rates.html": RATES})
        page = taken.get("savings-rates.html") or {}
        check("1 the page is indexed", page.get("status") == "indexed", (page.get("status"), page.get("error")))

        indexed = "\n".join(chunks(k, page))
        check(
            "2 all three body paragraphs are indexed, not only the small article",
            all(text in indexed for text in BODY),
            {"missing": [text for text in BODY if text not in indexed], "indexed": indexed},
        )
        check(
            "3 the small article is indexed with the page it sits on",
            "The Quay Street branch reopens in March." in indexed,
            indexed,
        )
        found = search(k, base, "What interest does the Fixed Term account pay?")
        check(
            "4 a search for a rate in the body returns its paragraph from the page",
            any(
                "Fixed Term account pays 3.4 percent" in p["text"] and p.get("itemId") == page.get("id") for p in found
            ),
            [(p.get("itemId"), p["text"][:80]) for p in found],
        )
    finish()


if __name__ == "__main__":
    main()
