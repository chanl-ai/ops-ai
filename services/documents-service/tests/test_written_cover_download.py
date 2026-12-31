# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The Word file of a document with a cover. By failure mode: a fact on the cover is read as marks or cannot be read;
a long title is cut off; the cover runs onto a second page; a blank page follows the cover; a header shows on it, or
is lost after it; a cover picture is drawn without asking whether the person may read it, or is missing from the
file."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pypdfium2  # pyright: ignore[reportMissingTypeStubs]
import pytest
from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.run import Run

from ops_contracts import pieces as p
from ops_contracts.theme import DEFAULT_LOOK
from ops_documents import word
from ops_documents.exports import Exports
from ops_documents.store.exports import ExportRow
from ops_files_client import FileNotFound
from ops_identity.acting_for import ACTING_FOR_KIND
from ops_store.jobs import Job
from tests.test_exports import PNG

COVER: dict[str, Any] = {"id": "pc_0", "kind": "cover", "label": "Proposal", "title": "Offer", "subtitle": "{client}"}
BELOW: dict[str, Any] = {"id": "pc_1", "kind": "heading", "level": 1, "text": "Terms"}
ZONES: dict[str, Any] = {
    "header": {"left": [[{"kind": "text", "text": "Harbor"}]]},
    "firstHeader": {"left": [[{"kind": "text", "text": "On the cover"}]]},
}


def _made(pieces: list[dict[str, Any]], page: dict[str, Any] | None = None, **more: Any) -> Any:
    settings = p.PageSettings.model_validate(page or {})
    drawn = word.Drawn("Offer", 1, p.PIECES.validate_python(pieces), settings, {}, **more)
    return cast(Any, Document(io.BytesIO(word.build(drawn))))


def _runs(document: Any) -> list[Any]:
    cells = list({c._tc: c for t in document.tables[:1] for row in t.rows for c in row.cells}.values())
    return [r for c in cells for paragraph in c.paragraphs for r in paragraph.runs]


def _zone(part: Any) -> str:
    return "".join(x.text or "" for x in part._element.iter(qn("w:t")))


def test_a_fact_on_the_cover_is_plain_text_and_a_missing_one_can_be_read() -> None:
    set_ = _made([COVER], fields={"client": "**Alder** [x](https://x.test)"})
    assert "**Alder** [x](https://x.test)" in [r.text for r in _runs(set_)]

    missing = _made([COVER], labels={"client": "Client name"})
    (mark,) = [r for r in _runs(missing) if r.text == "[Client name]"]
    assert mark.font.highlight_color == WD_COLOR_INDEX.YELLOW
    assert str(mark.font.color.rgb) != "FFFFFF", "white on yellow cannot be read"


def test_figures_stand_over_their_labels_and_facts_under_theirs_with_their_fields_filled() -> None:
    front = {**COVER, "figures": [["{amount}", "Loan amount"], ["7 years", "To repay"]]}
    front["facts"] = [["Prepared for", "Marisol\n{client}"]]
    made = _made([front], fields={"client": "Alder"}, labels={"amount": "Amount"})
    _, figures, facts = made.tables[0].rows
    assert [c.text for c in figures.cells[:2]] == ["[Amount]\nLoan amount", "7 years\nTo repay"]
    assert facts.cells[0].text == "Prepared for\nMarisol\nAlder"
    (mark,) = [r for r in _runs(made) if r.text == "[Amount]"]
    assert mark.font.highlight_color == WD_COLOR_INDEX.YELLOW


def test_the_figures_share_the_size_of_the_widest_so_their_labels_sit_level() -> None:
    # Nine characters fit at the largest size; twelve take a smaller one, and then so do the short ones beside them.
    for widest, size in (("$7,303.29", Pt(22)), ("$7,303,299.2", Pt(17))):
        values = ["$480,000", "7 years", "7.25%", widest]
        made = _made([{**COVER, "figures": [[value, "Label"] for value in values]}])
        assert [r.font.size for r in _runs(made) if r.text in values] == [size] * 4, widest


def test_the_longest_cover_fits_the_smallest_page_without_cutting_words() -> None:
    page = {"orientation": "landscape", "margins": {"top": 50, "bottom": 50, "left": 50, "right": 50}}
    long = {**COVER, "title": "Long title " * 7, "subtitle": "S" * 120, "label": "L" * 40}
    long["figures"] = [["$4,800,000.0", "L" * 30]] * 4
    long["facts"] = [["L" * 30, "word " * 16]] * 4
    made = _made([long], page)
    heights = [row._tr.trPr.find(qn("w:trHeight")) for row in made.tables[0].rows]
    # "At least" grows with its words; "exact" would cut them off.
    assert [h.get(qn("w:hRule")) for h in heights] == ["atLeast"] * 3
    text_height = made.sections[0].page_height - made.sections[0].top_margin - made.sections[0].bottom_margin
    assert 0 < sum(int(h.get(qn("w:val"))) for h in heights) * 635 < text_height
    (title,) = [r for r in _runs(made) if r.text.startswith("Long title")]
    (short,) = [r for r in _runs(_made([COVER], page)) if r.text == "Offer"]
    assert title.font.size < short.font.size
    # The rows keep the air of a short cover under the block while the page has room for it.
    _, figures, facts = made.tables[0].rows
    airs = [row.cells[0].paragraphs[0].paragraph_format.space_before for row in (figures, facts)]
    assert airs == [Pt(20), Pt(12)]


def test_what_follows_a_cover_starts_page_two_with_no_blank_page() -> None:
    table = {"id": "pc_2", "kind": "table", "columns": ["A"], "rows": [["1"]]}
    breaker = {"id": "pc_9", "kind": "pageBreak"}
    for after in ([BELOW], [breaker, BELOW], [table], [breaker, table]):
        body = _made([COVER, *after]).element.body
        kinds = [x.tag.rsplit("}")[1] for x in body]
        start = kinds.index("tbl") + 1
        assert not [b for b in body.iter(qn("w:br")) if b.get(qn("w:type")) == "page"], after
        assert kinds[start] == "p", "a table right after the cover would join it"
        assert body[start].find(f"{qn('w:pPr')}/{qn('w:pageBreakBefore')}") is not None, after
        assert len(body.findall(f".//{qn('w:pageBreakBefore')}")) == 1


def test_the_cover_shows_no_header_and_the_next_page_does() -> None:
    for differs, on_cover in ((False, ""), (True, "On the cover")):
        page = {**ZONES, "differentFirstPage": differs}
        section = _made([COVER, BELOW], page).sections[0]
        assert section.different_first_page_header_footer
        assert (_zone(section.first_page_header), _zone(section.header)) == (on_cover, "Harbor")


def test_the_first_pages_header_can_be_read_on_the_cover_and_its_footer_on_white_paper() -> None:
    own = {"left": [[{"kind": "text", "text": "Cover sheet"}]]}
    made = _made([COVER, BELOW], {**ZONES, "differentFirstPage": True, "firstHeader": own, "firstFooter": own})
    section = made.sections[0]
    colours = {
        name: {str(Run(r, cast(Any, None)).font.color.rgb) for r in getattr(section, name)._element.iter(qn("w:r"))}
        for name in ("first_page_header", "first_page_footer", "header")
    }
    title = next(r for r in _runs(made) if r.text == "Offer")
    assert colours["first_page_header"] == {str(title.font.color.rgb)}
    assert str(title.font.color.rgb) not in colours["first_page_footer"] | colours["header"]


def _downloaded(refused: str | None) -> tuple[list[str], list[bytes], list[str]]:
    """The download job of a document whose cover has a picture and a logo, with `refused` not readable: the files
    asked for, what was kept, and the job's error."""
    now = datetime.now(UTC)
    row = ExportRow(
        id="exp_1", team="team_ops", item_id="fil_1", requested_by="usr_1", requester_email="james@bank.test",
        format="docx", version=1, status="preparing", progress=0, error_code=None, error_message=None,
        key_hash="k", created_at=now, updated_at=now,
    )  # fmt: skip
    claims = {
        "kind": ACTING_FOR_KIND, "act": {"sub": "service:documents"}, "tenant_id": "t1", "team_id": "team_ops",
        "sub": "usr_1", "email": "james@bank.test",
    }  # fmt: skip
    token = f"h.{base64.urlsafe_b64encode(json.dumps(claims).encode()).decode()}.s"
    asked: list[str] = []
    kept: list[bytes] = []
    errors: list[str] = []

    class Store:
        async def get(self, _: str) -> ExportRow:
            return row

        async def move(self, _: str, **given: object) -> None:
            if why := given.get("error"):
                errors.append(cast(tuple[str, str], why)[0])

    class Files:
        async def read_written(self, *_: object, **__: object) -> SimpleNamespace:
            piece = {**COVER, "pictureFileId": "fil_ground", "logoFileId": "fil_logo"}
            return SimpleNamespace(
                title="Offer", page=None, pieces=[piece], updated_at=None, fields={}, field_info={}, theme=None
            )

        async def get(self, *_: object) -> None:
            raise FileNotFound(404, "not_found", "private")

        async def read_picture(self, _tenant: str, _team: str, file_id: str, **__: object) -> bytes:
            asked.append(file_id)
            if file_id == refused:
                raise FileNotFound(404, "not_found", "not yours")
            return PNG

        async def keep_export(self, *given: object, **__: object) -> None:
            kept.append(cast(bytes, given[4]))

    class Tokens:
        async def token(self, **_: object) -> str:
            return token

    async def finish(*_: object) -> None:
        return None

    jobs = SimpleNamespace(jobs=SimpleNamespace(finish=finish))
    exports = Exports(cast(Any, Store()), cast(Any, Files()), cast(Any, Tokens), cast(Any, lambda: jobs))
    asyncio.run(exports.run(Job(1, "team_ops", "exp_1", 1, 0, 1, "t1", "export")))
    return asked, kept, errors


def test_a_download_asks_for_both_cover_pictures_as_the_person_and_stops_without_one() -> None:
    for refused in ("fil_ground", "fil_logo"):
        asked, kept, errors = _downloaded(refused)
        assert refused in asked and not kept and errors == ["bad_picture"], (refused, asked, errors)


def test_the_word_file_holds_the_cover_picture_and_logo() -> None:
    asked, kept, errors = _downloaded(None)
    assert not errors and sorted(asked) == ["fil_ground", "fil_logo"]
    made = cast(Any, Document(io.BytesIO(kept[0])))
    embeds = [x.get(qn("r:embed")) for x in made.element.body.iter(qn("a:blip"))]
    assert [made.part.related_parts[e].blob for e in embeds] == [PNG, PNG]
    assert len(list(made.element.body.iter(qn("wp:anchor")))) == 1, "one behind the page, the logo in its line"


_CONVERTER = "ops-ai/converter:dev"


# The note a document made from a template starts with, in the shaded box, as composing adds it.
NOTE: dict[str, Any] = {
    "kind": "text",
    "attrs": {"style": "callout"},
    "text": "This text is a starting point. Read every sentence and have the terms checked before you send it. "
    "Then delete this note.",
}


def _has_converter() -> bool:
    docker = shutil.which("docker")
    if not docker:
        return False
    found = subprocess.run([docker, "image", "inspect", _CONVERTER], capture_output=True, check=False)
    return not found.returncode


def _longest(word: str) -> dict[str, Any]:
    def said(limit: int) -> str:
        return ((word + " ") * limit)[:limit].rstrip()

    held = {**COVER, "label": said(40), "title": said(80), "subtitle": said(120)}
    held["figures"] = [["$4,800,000.0", said(30)]] * 4
    held["facts"] = [[said(30), said(39) + "\n" + said(40)]] * 4
    return held


@pytest.mark.skipif(not _has_converter(), reason=f"needs docker and the {_CONVERTER} image")
def test_a_cover_is_one_page_whatever_it_holds(tmp_path: Path) -> None:
    """Page counts as a reader lays them out: ordinary words that wrap, the widest letters and one long word, on the
    smallest and the usual margins of both papers."""
    words = {"short": "to", "plain": "Equipment", "wide": "WWWWWWWW", "unbroken": "M" * 120}
    figure = "$4,800,000.0"
    names: list[str] = []

    def made(
        name: str,
        word_: str,
        settings: dict[str, Any],
        theme: dict[str, Any] | None = None,
        below: tuple[dict[str, Any], ...] = (),
    ) -> None:
        page = p.PageSettings.model_validate(settings)
        pieces = p.PIECES.validate_python([_longest(word_), *below])
        drawn = word.Drawn("Offer", 1, pieces, page, {}, theme=theme)
        (tmp_path / f"{name}.docx").write_bytes(word.build(drawn))
        names.append(name)

    # The default look is Calibri; a team may choose any of the others.
    look = DEFAULT_LOOK.model_dump(by_alias=True)
    fonts = ("Arial", "Cambria", "Georgia", "Times New Roman")
    others = {f.split()[0].lower(): {**look, "headingFont": f, "textFont": f} for f in fonts}
    running = [[{"kind": "text", "text": "Harbor"}]] * 3
    own = {"differentFirstPage": True, "firstHeader": {"left": running}, "firstFooter": {"left": running}}
    for size in ("A4", "Letter"):
        for turn in ("portrait", "landscape"):
            for margin in (5, 20, 50):
                margins = dict.fromkeys(("top", "bottom", "left", "right"), margin)
                page = {"size": size, "orientation": turn, "margins": margins}
                name = f"{size}-{turn}-{margin}"
                for case, word_ in words.items():
                    made(f"{case}-{name}", word_, page)
                    for font, theme in others.items():
                        made(f"{font}-{case}-{name}", word_, page, theme)
                made(f"own-header-{name}", "Equipment", {**page, **own})
                # The note stands on the cover's page: the cover gives up its height.
                made(f"note-{name}", "Equipment", page, below=(NOTE,))
    tmp_path.chmod(0o777)
    run = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "sh", "-e", "HOME=/tmp"]
    # Given a few hundred documents at once the converter leaves the last ones out and still ends well.
    for start in range(0, len(names), 60):
        files = " ".join(f"'/work/{name}.docx'" for name in names[start : start + 60])
        # Written inside the container and copied out: soffice writing straight into a folder shared from a Mac
        # now and then leaves an empty PDF and still exits 0.
        script = f"soffice --headless --convert-to pdf --outdir /tmp/out {files} && cp /tmp/out/*.pdf /work/"
        subprocess.run(
            [*run, "-v", f"{tmp_path}:/work", _CONVERTER, "-c", script], capture_output=True, check=True, timeout=600
        )
    pages = {name: len(cast(Any, pypdfium2.PdfDocument(tmp_path / f"{name}.pdf"))) for name in names}
    over = {name: n for name, n in pages.items() if n != 1}
    broken = [
        name
        for name in names
        if cast(Any, pypdfium2.PdfDocument(tmp_path / f"{name}.pdf"))[0].get_textpage().get_text_range().count(figure)
        != 4
    ]
    assert not broken, f"{len(broken)} of {len(names)} covers break a figure: {broken}"
    assert not over, f"{len(over)} of {len(names)} covers: {over}"
