# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Builds a `ParsedDocument` from a stream of headings, paragraphs and tables in reading order."""

from __future__ import annotations

from typing import Any, Literal

from ops_ingest.models import Paragraph, ParsedDocument, Section, SourceMetadata, Table


class LockedFileError(ValueError):
    """An Office file saved with a password."""

    code: Literal["locked_file"] = "locked_file"

    def __init__(self, filename: str) -> None:
        super().__init__(f"{filename} was saved with a password")


class UnreadableFileError(ValueError):
    """A file that is not the Office package its name says it is."""

    code: Literal["unreadable_file"] = "unreadable_file"

    def __init__(self, filename: str, kind: str) -> None:
        super().__init__(f"{filename} is not {kind} file that can be opened")


_CORE_PROPERTIES = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"


def package_properties(package: Any) -> Any | None:
    """The title, author and dates a Word or PowerPoint file carries; None for a file with no properties part, where
    python-docx and python-pptx would make one titled "Word Document" or "PowerPoint Presentation" and dated now."""
    try:
        package.part_related_by(_CORE_PROPERTIES)
    except KeyError:
        return None
    return package.core_properties


class DocumentBuilder:
    def __init__(self) -> None:
        self._stack: list[tuple[int, str]] = []
        self._sections: list[Section] = [Section()]
        self.warnings: list[str] = []
        self.ocr_pages: list[int] = []
        self.pages_without_text: list[int] = []
        self.pages_without_words: list[int] = []
        self.removed_chars = 0

    def heading(
        self, text: str, level: int, page: int | None = None, *, furniture: bool = False, main: bool = False
    ) -> None:
        text = " ".join(text.split())
        if not text:
            return
        level = max(1, level)
        while self._stack and self._stack[-1][0] >= level:
            self._stack.pop()
        self._stack.append((level, text))
        path = [t for _, t in self._stack]
        section = Section(heading_path=path, level=level, blocks=[], page=page, furniture=furniture, main=main)
        self._sections.append(section)

    def break_at(self, page: int | None) -> None:
        """Starts a new section under the same headings from `page`, so what follows is cited at its own page rather
        than at the page its section began on."""
        last = self._sections[-1]
        if not last.blocks:
            last.page = page
            return
        path = [t for _, t in self._stack]
        self._sections.append(Section(heading_path=path, level=last.level, blocks=[], page=page))

    def paragraph(self, text: str, page: int | None = None, *, furniture: bool = False, main: bool = False) -> None:
        text = text.strip()
        if text:
            self._current(page).blocks.append(Paragraph(text=text, page=page, furniture=furniture, main=main))

    def table(
        self,
        headers: list[str],
        rows: list[list[str]],
        *,
        page: int | None = None,
        caption: str | None = None,
        sheet: str | None = None,
        keep_as_table: bool = True,
        furniture: bool = False,
        main: bool = False,
    ) -> None:
        headers = [" ".join(h.split()) for h in headers]
        rows = [[" ".join(c.split()) for c in row] for row in rows if any(c.strip() for c in row)]
        if not headers and not rows:
            return
        table = Table(
            headers=headers, rows=rows, caption=caption, page=page, sheet=sheet, furniture=furniture, main=main
        )
        if keep_as_table:
            self._current(page).blocks.append(table)
        else:
            self.paragraph(table.as_text(), page, furniture=furniture, main=main)

    def _current(self, page: int | None) -> Section:
        section = self._sections[-1]
        if section.page is None:
            section.page = page
        return section

    def build(self, *, title: str | None, source: SourceMetadata) -> ParsedDocument:
        sections = [s for s in self._sections if s.blocks or s.heading_path]
        first_heading = next((s.heading_path[0] for s in sections if s.heading_path), None)
        resolved = title or source.title or first_heading or source.filename
        return ParsedDocument(
            title=resolved,
            source=source,
            sections=sections,
            ocr_pages=self.ocr_pages,
            pages_without_text=self.pages_without_text,
            pages_without_words=self.pages_without_words,
            removed_chars=self.removed_chars,
            warnings=self.warnings,
        )
