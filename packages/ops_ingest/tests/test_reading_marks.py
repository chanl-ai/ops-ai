"""HTML furniture kept in the reading and dropped by cleaning, by failure mode: furniture lost from the reading (so a
cleaning change reads the page again), furniture left in after cleaning, and a page with no main element emptied by
"main content only"."""

from __future__ import annotations

from ops_ingest.reading import ReadingSettings, read, to_parsed_document

PAGE = b"""<html><head><title>Late claims</title></head><body>
<nav class="site-nav"><a href="/">Home</a> <a href="/claims">Claims</a></nav>
<div class="cookie-banner"><p>We use cookies to improve this site.</p></div>
<main><h1>Telling us late</h1><p>You can still claim after 30 days if the delay did not harm our assessment.</p></main>
<aside><p>Related: motor claims time limits</p></aside>
<footer><p>Copyright 2026 Harbour Insurance</p></footer>
</body></html>"""

NO_MAIN = b"""<html><body><h1>Rates</h1><p>The standard variable rate is 6.1 percent.</p>
<footer><p>Terms apply</p></footer></body></html>"""


def _text(furniture: bool, main_content: bool, page: bytes = PAGE) -> str:
    reading = read(page, filename="page.html", mime_type="text/html", settings=ReadingSettings(ocr="off"))
    return to_parsed_document(reading, furniture=furniture, main_content=main_content).plain_text()


def test_the_reading_keeps_furniture_marked_so_cleaning_needs_no_second_read() -> None:
    reading = read(PAGE, filename="page.html", mime_type="text/html", settings=ReadingSettings(ocr="off"))
    blocks = [b for p in reading.pages for b in p.blocks]
    marked = {b.text for b in blocks if b.furniture}
    assert {"We use cookies to improve this site.", "Copyright 2026 Harbour Insurance"} <= marked, marked
    assert any(b.main and "30 days" in b.text for b in blocks)
    assert "We use cookies" in _text(furniture=False, main_content=False)


def test_cleaning_drops_furniture_and_keeps_the_main_content() -> None:
    cleaned = _text(furniture=True, main_content=False)
    assert "cookies" not in cleaned and "Copyright" not in cleaned and "Home" not in cleaned, cleaned
    assert "Related: motor claims" not in cleaned
    main = _text(furniture=False, main_content=True)
    assert "30 days" in main and "Related" not in main and "cookies" not in main, main


def test_main_content_only_keeps_a_page_with_no_main_element_whole() -> None:
    assert "6.1 percent" in _text(furniture=True, main_content=True, page=NO_MAIN)


DOCS_SITE = b"""<html><body>
<div id="nd-notebook-layout" class="grid [--fd-sidebar-width:0px] md:px-6">
<aside class="sidebar"><a href="/docs">Docs</a> <a href="/api">API</a></aside>
<div class="sidebar-wrapper"><main><article><h1>Service map</h1>
<p>Each service owns its own tables and migrations.</p></article></main></div>
</div></body></html>"""


def test_a_layout_named_for_its_sidebar_still_keeps_its_article() -> None:
    """A docs site's layout carries utility classes such as `[--fd-sidebar-width:0px]` and wraps its main content in a
    "sidebar" element: read as furniture, every page of the site cleaned down to nothing."""
    cleaned = _text(furniture=True, main_content=True, page=DOCS_SITE)
    assert "owns its own tables" in cleaned and "API" not in cleaned, cleaned


WHOLE_PAGE_FORM = b"""<html><body><form id="aspnetForm" method="post" action="./visiting">
<h1>Visiting hours</h1><p>Wards are open to visitors from 2 pm to 8 pm every day.</p>
<h2>Children</h2><p>Children under twelve visit with an adult and stay no longer than one hour.</p>
</form></body></html>"""

FORM_AROUND_MAIN = b"""<html><body><form name="page" action="/tariff">
<nav><a href="/">Home</a> <a href="/depots">Depots</a></nav>
<main><h1>Pallet tariff</h1><p>A standard pallet costs 48 euros between any two depots.</p></main>
</form>
<form role="search" class="site-search"><label>Search the freight site</label><input name="q"><button>Go</button></form>
</body></html>"""


def test_a_form_that_wraps_the_page_keeps_its_text_and_a_small_search_form_is_still_dropped() -> None:
    """Sites built on one page-wide form put every heading and paragraph inside it: read as furniture, each page of
    the site cleaned down to nothing under the website defaults."""
    wards = _text(furniture=True, main_content=True, page=WHOLE_PAGE_FORM)
    assert "2 pm to 8 pm" in wards and "no longer than one hour" in wards, wards
    freight = _text(furniture=True, main_content=True, page=FORM_AROUND_MAIN)
    assert "48 euros" in freight, freight
    assert "Search the freight site" not in freight and "Depots" not in freight, freight


SMALL_ARTICLE = b"""<html><body><h1>Savings rates</h1>
<p>The easy access account pays 3.1 percent on balances up to 20,000 pounds.</p>
<p>The one-year fixed account pays 4.4 percent and cannot be closed early.</p>
<p>Interest is paid on the last working day of each month.</p>
<article class="teaser"><h2>News</h2><p>Our Leeds branch has moved.</p></article>
</body></html>"""


def test_main_content_only_keeps_the_page_when_its_one_article_is_a_small_part_of_it() -> None:
    """A page with no main element and a short article beside its text (a news teaser, a comment): taking the article
    for the page dropped everything else without a word."""
    cleaned = _text(furniture=True, main_content=True, page=SMALL_ARTICLE)
    assert "3.1 percent" in cleaned and "4.4 percent" in cleaned and "last working day" in cleaned, cleaned
