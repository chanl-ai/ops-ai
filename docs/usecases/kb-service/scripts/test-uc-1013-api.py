# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1013 a website page inside one form is indexed with its text, api layer:
docs/usecases/kb-service/a-website-page-inside-one-form.md. A website source crawls three pages of the fake help site
(docs/usecases/lib/fake_help_site.py) with its default cleaning: page furniture removed, main content only. Every
service runs on the use case's own ports and database; no model is called."""

from __future__ import annotations

from html_pages import chunks, headings, search, site_source, website
from usecase_harness import check, finish

# A page as a forms framework serves it: the whole body sits inside one form.
VISITING = """<html><head><title>Visiting hours</title></head><body>
<form method="post" action="/visit/visiting-hours" id="page-form">
<input type="hidden" name="page-state" value="b2f1c0">
<h1>Visiting hours</h1>
<p>Eastfield Hospital welcomes visitors on every ward from 2 pm to 8 pm.</p>
<h2>Children's ward</h2>
<p>Parents and carers may stay on the children's ward overnight.</p>
<h2>Intensive care</h2>
<p>Intensive care admits two visitors at a time, after a call to the ward desk.</p>
</form></body></html>"""

# A page with a small search form beside its main content.
PARKING = """<html><head><title>Parking for visitors</title></head><body>
<form role="search" action="/search"><label for="q">Search the hospital site</label>
<input id="q" name="q" type="search"><button type="submit">Find a department</button></form>
<main><h1>Parking for visitors</h1>
<p>Visitor parking at Eastfield Hospital is in car park C beside the east entrance.</p>
<p>The first thirty minutes are free, and a day ticket costs four dollars.</p></main>
</body></html>"""

# A restaurant's page whose main content holds sections named like page furniture, beside a real menu of links.
KITCHEN = """<html><head><title>Harbour Kitchen</title></head><body>
<nav class="menu"><a href="/">Home</a> <a href="/dining/vouchers">Gift vouchers</a>
<a href="/dining/private-hire">Private hire</a></nav>
<main><h1>Harbour Kitchen</h1>
<section class="menu-item"><h2>Smoked haddock chowder</h2>
<p>The chowder is served with soda bread and costs eleven dollars.</p></section>
<section id="cookie-policy"><h2>Cookie policy</h2>
<p>Harbour Kitchen sets one cookie, which keeps a table booking open for twenty minutes.</p>
<p>The booking cookie is deleted when the browser closes.</p></section>
</main></body></html>"""

PAGES = {"/visit/visiting-hours": VISITING, "/visit/parking": PARKING, "/dining/harbour-kitchen": KITCHEN}


def main() -> None:
    with website("uc-1013", PAGES) as (k, site):
        base, _src, taken = site_source(k, site, "Visitor information", ["/visit/**", "/dining/**"])
        check(
            "1 the website source takes in the three pages and indexes each",
            {path: taken.get(path, {}).get("status") for path in PAGES} == dict.fromkeys(PAGES, "indexed"),
            {path: (item.get("status"), item.get("error")) for path, item in taken.items()},
        )

        page = taken.get("/visit/visiting-hours")
        visiting, under = "\n".join(chunks(k, page)), headings(k, page)
        wanted = [
            "welcomes visitors on every ward from 2 pm to 8 pm",
            "may stay on the children's ward overnight",
            "two visitors at a time",
        ]
        check(
            "2 the page inside one form is indexed with its paragraphs, each under its heading",
            all(text in visiting for text in wanted) and "Children's ward" in under and "Intensive care" in under,
            {"missing": [text for text in wanted if text not in visiting], "headings": under, "indexed": visiting},
        )
        found = search(k, base, "How many visitors does intensive care admit at a time?")
        check(
            "3 a search for a fact on the form page returns its passage, citing the page",
            any(
                "two visitors at a time" in p["text"] and str(p.get("url", "")).endswith("/visit/visiting-hours")
                for p in found
            ),
            [(p.get("url"), p["text"][:80]) for p in found],
        )

        parking = "\n".join(chunks(k, taken.get("/visit/parking")))
        check(
            "4 a small search form is left out and the page's main text is kept",
            "car park C beside the east entrance" in parking
            and "a day ticket costs four dollars" in parking
            and "Search the hospital site" not in parking
            and "Find a department" not in parking,
            parking,
        )

        page = taken.get("/dining/harbour-kitchen")
        kitchen, under = "\n".join(chunks(k, page)), headings(k, page)
        kept = [
            "served with soda bread and costs eleven dollars",
            "keeps a table booking open for twenty minutes",
            "deleted when the browser closes",
        ]
        check(
            "5 main-content sections named menu-item and cookie-policy are indexed, and the menu of links is not",
            all(text in kitchen for text in kept)
            and "Smoked haddock chowder" in under
            and "Cookie policy" in under
            and "Gift vouchers" not in kitchen
            and "Private hire" not in kitchen,
            {"missing": [text for text in kept if text not in kitchen], "headings": under, "indexed": kitchen},
        )
    finish()


if __name__ == "__main__":
    main()
