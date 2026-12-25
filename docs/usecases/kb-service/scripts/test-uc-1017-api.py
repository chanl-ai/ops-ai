# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1017 a document emptied by cleaning says why, api layer:
docs/usecases/kb-service/a-document-emptied-by-cleaning-says.md. Two HTML files in a file source with cleaning on
(page furniture removed, main content only), read by the run's own kb-service, files-service and documents-service; no
model is called."""

from __future__ import annotations

import re

from html_pages import chunks, file_source, knowledge
from usecase_harness import check, data, finish

# A page that is only furniture: a menu, a cookie banner and a footer.
MENU_ONLY = """<html><head><title>Claims menu</title></head><body>
<nav class="site-nav"><a href="/">Home</a> <a href="/claims">Claims</a> <a href="/contact">Contact</a></nav>
<div class="cookie-banner"><p>We use cookies to remember your claim preferences.</p></div>
<footer><p>Harbour Insurance claims line, open every day.</p></footer></body></html>"""

# The same furniture around a main article.
LATE = """<html><head><title>Telling us late</title></head><body>
<nav class="site-nav"><a href="/">Home</a> <a href="/claims">Claims</a> <a href="/contact">Contact</a></nav>
<div class="cookie-banner"><p>We use cookies to remember your claim preferences.</p></div>
<main><h1>Telling us late</h1>
<p>You can still claim after the 30 day window if the delay did not harm our assessment of the damage.</p></main>
<footer><p>Harbour Insurance claims line, open every day.</p></footer></body></html>"""

NO_TEXT = "The document has no text to index."


def main() -> None:
    with knowledge("uc-1017") as k:
        _base, taken = file_source(k, "Claims", {"claims-menu.html": MENU_ONLY, "telling-us-late.html": LATE})
        menu, late = taken.get("claims-menu.html") or {}, taken.get("telling-us-late.html") or {}
        check("1 the page that is only furniture is listed as failed", menu.get("status") == "failed", menu)

        said = str(menu.get("error") or "")
        count = re.search(r"\((\d+) characters?\)", said)
        check(
            "2 its error says cleaning removed all of its text, with how many characters",
            "leaning removed" in said and count is not None and int(count.group(1)) > 40 and said != NO_TEXT,
            said,
        )
        shown = data(k.get(f"/v1/items/{menu.get('id')}")) or {}
        check(
            "3 the document's own page gives the same reason and names the settings to turn off",
            shown.get("error") == said and "Remove page furniture" in said and "Main content only" in said,
            shown.get("error"),
        )

        indexed = "\n".join(chunks(k, late))
        check(
            "4 a page with an article in the same source is indexed, without its menu, banner or footer",
            late.get("status") == "indexed"
            and "claim after the 30 day window" in indexed
            and "cookies" not in indexed
            and "claims line" not in indexed,
            {"status": late.get("status"), "error": late.get("error"), "indexed": indexed},
        )
    finish()


if __name__ == "__main__":
    main()
