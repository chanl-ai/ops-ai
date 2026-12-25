# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1016 a cleaned page keeps a sentence that starts like boilerplate, api layer:
docs/usecases/kb-service/a-cleaned-page-keeps-a-sentence.md. A website source crawls one page of the fake help site
(docs/usecases/lib/fake_help_site.py); a website source's split removes boilerplate lines and leftover markup. Every
service runs on the use case's own ports and database; no model is called."""

from __future__ import annotations

from html_pages import chunks, search, site_source, website
from usecase_harness import check, finish

SENTENCE = "Copyright in a commissioned design passes to the client on final payment."
RULE = "Approve when rate < 5 and term > 3 years"
NOTICE = "Copyright 2026 Northgate Clinics"
SHARE = "Share this page"

# Two sentences that open like boilerplate or read like markup, beside a real copyright notice and a share prompt.
TERMS = f"""<html><head><title>Design and finance terms</title></head><body>
<main><h1>Design and finance terms</h1>
<p>Northgate Clinics commissions signs and leaflets from outside designers.</p>
<p>{SENTENCE}</p>
<h2>Equipment finance</h2>
<p>{RULE.replace("<", "&lt;").replace(">", "&gt;")}</p>
<p>{SHARE}</p>
<p>{NOTICE}</p>
</main></body></html>"""

PAGES = {"/terms/design-and-finance": TERMS}


def main() -> None:
    with website("uc-1016", PAGES) as (k, site):
        base, src, taken = site_source(k, site, "Clinic terms", ["/terms/**"])
        page = taken.get("/terms/design-and-finance") or {}
        check(
            "1 the website source cleans boilerplate lines and indexes the page",
            page.get("status") == "indexed" and "clean" in src["ingest"]["strategies"],
            {"status": page.get("status"), "error": page.get("error"), "strategies": src["ingest"]["strategies"]},
        )

        indexed = "\n".join(chunks(k, page))
        check("2 a sentence that opens with Copyright is indexed whole", SENTENCE in indexed, indexed)
        check("3 a comparison written with < and > is indexed whole", RULE in indexed, indexed)
        check(
            "4 the bare copyright notice and the share prompt are not indexed",
            NOTICE not in indexed and SHARE not in indexed and "commissions signs and leaflets" in indexed,
            indexed,
        )
        found = search(k, base, "Who holds copyright in a commissioned design?")
        check(
            "5 a search for the sentence returns it from the page",
            any(SENTENCE in p["text"] and p.get("itemId") == page.get("id") for p in found),
            [(p.get("itemId"), p["text"][:80]) for p in found],
        )
    finish()


if __name__ == "__main__":
    main()
