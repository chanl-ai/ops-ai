"""HTML furniture kept in the reading and dropped by cleaning, by failure mode: furniture lost from the reading (so a
cleaning change reads the page again), furniture left in after cleaning, and a page with no main element emptied by
"main content only"; and a footer that cleaning keeps joined to the passage before it."""

from __future__ import annotations

import io

import pytest
from docx import Document

from ops_ingest.models import IngestSettings
from ops_ingest.reading import ReadingSettings, read, to_parsed_document
from ops_ingest.split import split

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


DINNER_MENU = b"""<html><body>
<nav class="menu"><a href="/">Home</a> <a href="/book">Book a table</a> <a href="/gift-cards">Gift cards</a></nav>
<main><h1>Dinner</h1>
<section class="menu-item"><h2>Braised lamb shoulder</h2>
<p>Cooked for six hours and served with white beans. Contains celery.</p></section>
<div class="menu-list"><h2>Desserts</h2>
<p>The almond tart contains nuts and is baked without gluten.</p></div>
</main></body></html>"""

POLICY_PAGE = b"""<html><body>
<nav class="menu"><a href="/">Home</a> <a href="/quote">Get a quote</a></nav>
<main><h1>How we use your data</h1>
<section id="cookie-policy"><h2>Cookie policy</h2>
<p>The quote form stores your postcode for 30 days so you can come back to an unfinished quote.</p>
<p>You can withdraw your agreement at any time from your account page.</p></section>
</main></body></html>"""


def test_a_section_of_the_main_content_named_menu_or_cookie_keeps_its_text() -> None:
    """A restaurant's dishes sit in "menu-item" sections and an insurer's cookie policy in a "cookie-policy" section,
    each with its own heading and paragraphs: one word of the name read as furniture, so the dishes and the policy
    were dropped from the page."""
    dinner = _text(furniture=True, main_content=True, page=DINNER_MENU)
    assert "Braised lamb shoulder" in dinner and "Contains celery" in dinner, dinner
    assert "almond tart contains nuts" in dinner, dinner
    policy = _text(furniture=True, main_content=True, page=POLICY_PAGE)
    assert "stores your postcode for 30 days" in policy and "withdraw your agreement" in policy, policy
    for page in (DINNER_MENU, POLICY_PAGE):
        links_dropped = _text(furniture=True, main_content=False, page=page)
        assert "Book a table" not in links_dropped and "Get a quote" not in links_dropped, links_dropped


LIST_WITH_A_BANNER_ITEM = b"""<html><body>
<main><h1>Collecting your parcel</h1><p>Come to the counter during opening hours.</p>
<ul><li>Bring your card.</li>
<li class="cookie-banner">We use cookies to improve this site.</li>
<li>Bring photo ID.</li></ul>
</main></body></html>"""


def test_a_list_item_that_is_page_furniture_is_marked_alone() -> None:
    """A list was read as one block carrying the list's own marks, so a cookie notice sitting as one item among the
    things to bring was never marked as furniture and stayed in the cleaned page."""
    reading = read(
        LIST_WITH_A_BANNER_ITEM, filename="page.html", mime_type="text/html", settings=ReadingSettings(ocr="off")
    )
    blocks = [b for p in reading.pages for b in p.blocks]
    furniture = "\n".join(b.text for b in blocks if b.furniture)
    content = "\n".join(b.text for b in blocks if not b.furniture)
    assert "We use cookies to improve this site." in furniture, furniture
    assert "Bring your card." not in furniture and "Bring photo ID." not in furniture, furniture
    assert "Bring your card." in content and "Bring photo ID." in content, content
    assert "We use cookies" not in content, content


def _form() -> bytes:
    d = Document()
    d.add_heading("Wire fees", level=1)
    d.add_paragraph("A wire costs four euros and is booked the same day.")
    d.sections[0].footer.paragraphs[0].text = "Form 88-B, uncontrolled when printed"
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


@pytest.mark.parametrize(
    ("data", "name", "body", "footer"),
    [
        (
            _form(),
            "fees.docx",
            "A wire costs four euros and is booked the same day.",
            "Form 88-B, uncontrolled when printed",
        ),
        (NO_MAIN, "rates.html", "The standard variable rate is 6.1 percent.", "Terms apply"),
    ],
    ids=["word", "web page"],
)
def test_a_footer_kept_in_a_file_without_pages_is_a_piece_of_its_own(
    data: bytes, name: str, body: str, footer: str
) -> None:
    doc = to_parsed_document(read(data, filename=name, settings=ReadingSettings(ocr="off")))
    pieces = [c.text for c in split(doc, IngestSettings(strategies=["structure"])).chunks]
    assert pieces == [body, footer], pieces
