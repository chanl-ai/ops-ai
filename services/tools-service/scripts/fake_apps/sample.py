"""The sample space every fake app starts with, in each app's own words for an area and a folder: two areas ("Loan
policies" and "Store operations"), three folders (Fees, Travel, Opening hours), eight pages that each hold one sentence
no other page has, one attachment (a PDF with a text page, on "Fees 2026") and one page only a group may read ("Fee
waivers"). In Confluence an area is a space and a folder a parent page; in SharePoint an area is a site with one
library, a folder a folder and a page a Markdown file, with the PDF beside "Fees 2026"; in Zendesk an area is a
category, a folder a section and a page an article, with "Fee waivers" limited to a user segment.

`edit`, `delete`, `restrict` and `fail` name the page a command changes when it is given none."""

from __future__ import annotations

from dataclasses import dataclass

from .confluence import FakeConfluence
from .graph import FakeGraph
from .zendesk import FakeZendesk

LOAN, STORE = "Loan policies", "Store operations"
# The page `edit` and `restrict` change, and what it says before and after an edit.
FEES = "Fees 2026"
FEE_BEFORE = "The late fee is 25 dollars."
FEE_AFTER = "The late fee is 30 dollars."
# The page `delete` takes away.
KING_STREET = "Opening hours, King Street"
# The group `restrict` leaves as the page's only readers, and the readers of the page that starts restricted.
READERS = "loan-officers"
RESTRICTED = "Fee waivers"
ATTACHMENT = "Fee schedule 2026.pdf"
ATTACHMENT_SAYS = "The fee schedule was approved by the pricing committee."


@dataclass(frozen=True)
class SamplePage:
    id: str
    area: str
    folder: str
    title: str
    says: str


PAGES = (
    SamplePage("1101", LOAN, "Fees", FEES, FEE_BEFORE),
    SamplePage("1102", LOAN, "Fees", "Fees 2025", "The account opening charge was 10 dollars in 2025."),
    SamplePage("1103", LOAN, "Fees", RESTRICTED, "A waiver needs the approval of a branch manager."),
    SamplePage("1201", LOAN, "Travel", "Travel to branch audits", "Book rail tickets seven days ahead of an audit."),
    SamplePage("1202", LOAN, "Travel", "Travel expenses", "Meals on a trip are repaid up to 40 dollars a day."),
    SamplePage("2101", STORE, "Opening hours", KING_STREET, "King Street opens at nine and closes at six."),
    SamplePage("2102", STORE, "Opening hours", "Opening hours, Harbour Road", "Harbour Road opens at eight."),
    SamplePage("2103", STORE, "Opening hours", "Holiday closures", "Every store is closed on the first of January."),
)
SPACES = {LOAN: "LOAN", STORE: "STORE"}
# SharePoint: each area's site id, address slug and library drive id.
SITES = {
    LOAN: ("contoso.sharepoint.com,10a1,20b1", "loan-policies", "b!loan-policies"),
    STORE: ("contoso.sharepoint.com,10a2,20b2", "store-operations", "b!store-operations"),
}
LIBRARY = "Documents"
ATTACHMENT_ID = "att1101a"
# Zendesk: each area's category id, each folder's section id, the attachment's id and the user segment that alone
# reads a restricted article.
CATEGORIES = {LOAN: 501, STORE: 502}
SECTIONS = {"Fees": 601, "Travel": 602, "Opening hours": 603}
ARTICLE_ATTACHMENT = 9001
SEGMENT = 7001


def pdf(text: str) -> bytes:
    """A one-page PDF that says `text`, with a cross-reference table a reader accepts."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{at:010d} 00000 n \n".encode() for at in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def html(page: SamplePage, says: str | None = None) -> str:
    return f"<h1>{page.title}</h1><p>{says or page.says}</p>"


def markdown(page: SamplePage, says: str | None = None) -> bytes:
    return f"# {page.title}\n\n{says or page.says}\n".encode()


def load_confluence(wiki: FakeConfluence) -> None:
    for area, key in SPACES.items():
        wiki.add_space(key, area)
    for p in PAGES:
        wiki.add(SPACES[p.area], p.id, p.title, html(p), [p.folder])
    wiki.attach("1101", ATTACHMENT_ID, ATTACHMENT, pdf(ATTACHMENT_SAYS), "application/pdf")
    wiki.restrict(by_title(RESTRICTED).id, READERS)


def load_graph(graph: FakeGraph) -> None:
    for area, (site, slug, drive) in SITES.items():
        graph.add_site(site, area, slug)
        graph.add_library(site, drive, LIBRARY)
    folders: set[tuple[str, str]] = set()
    for p in PAGES:
        drive = SITES[p.area][2]
        if (drive, p.folder) not in folders:
            folders.add((drive, p.folder))
            graph.add(drive, f"f{len(folders)}", p.folder, "", is_folder=True)
        graph.add(drive, p.id, f"{p.title}.md", p.folder, markdown(p), "text/markdown")
    graph.add(SITES[LOAN][2], ATTACHMENT_ID, ATTACHMENT, "Fees", pdf(ATTACHMENT_SAYS), "application/pdf")
    graph.restrict(SITES[LOAN][2], by_title(RESTRICTED).id, READERS)


def load_zendesk(help_centre: FakeZendesk) -> None:
    """The sample space as a help centre: an area is a category, a folder a section and a page an article."""
    for area, category in CATEGORIES.items():
        help_centre.add_category(category, area)
    for p in PAGES:
        help_centre.add_section(SECTIONS[p.folder], CATEGORIES[p.area], p.folder)
        help_centre.add(int(p.id), SECTIONS[p.folder], p.title, html(p))
    help_centre.attach(int(by_title(FEES).id), ARTICLE_ATTACHMENT, ATTACHMENT, pdf(ATTACHMENT_SAYS), "application/pdf")
    help_centre.restrict(int(by_title(RESTRICTED).id), SEGMENT)


def load(graph: FakeGraph, wiki: FakeConfluence) -> None:
    """The sample space into both apps."""
    load_graph(graph)
    load_confluence(wiki)


def by_title(title: str) -> SamplePage:
    return next(p for p in PAGES if p.title == title)
