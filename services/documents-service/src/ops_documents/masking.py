"""What a person in a team that masks personal data reads (`Extractor.sees_masked(who)`); nothing stored changes.

A reading and a layout: page text, blocks, lines, table cells and captions, words and form field values, masked by
the same rule as extracted fields (`ops_pii.masked`) through `masked_reading` and `masked_layout`. A word, a line and
a table cell are each a piece of the page, and the rule reads context: a phone number is two words, a card number
four, and a lettered account id is personal data only by the label before it, on the same line, on the line above or
in the cell beside it. So a page is masked in two passes. The first masks each text that carries its own context (the
page's text, each block, each line, each table cell under the label of its row or the header of its column, each form
field under its name) and notes every piece of text the rule hid. The second shows every text and every word with
those pieces hidden, so no piece the page's text hides reads in a word, a line or a cell. A piece hidden once is
hidden wherever it reads on that page. Only text changes: ids, boxes, order, confidence and the number of blocks,
cells and words stay. Never mask a word, a line or a cell on its own text alone, and never store the masked form.

Every other answer (a read, a classification, a split, a document type with its versions, samples, examples, test
runs and template suggestions) goes through `seen`, which reads one table, MARKS: each place an answer can hold
something, and what such a reader gets there. A place the table does not name is left out. A read with no saved
document type answers its `envelope` only."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from itertools import batched, groupby
from typing import Literal, cast

from ops_extract.shapes import FieldDefinition, Layout, children
from ops_extract.shapes import LayoutBlock as LayoutBlockShape
from ops_extract.shapes import LayoutWord as LayoutWordShape
from ops_pii import field_kind, may_name_an_account, names_an_id
from ops_pii import masked as _masked_json
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.narrow import json_list, json_object, required

_PIECE = re.compile(r"\S+")
# What a piece may carry at its ends that a word of the same number may not: "6789." in a sentence, "6789" as a word.
_ENDS = ".,;:!?\"'"
# What a reader of masked values gets in place of a text nothing can judge, or a number a text field holds:
# `ops_pii`'s mark of a value with nothing left, which no save takes back.
HIDDEN_TEXT = "••••"
# The most words aligned at once, and how many words back a run of a page's words starts, so a label at the end of one
# run still stands before its value.
_RUN = 400
_OVERLAP = 20


def masked(value: JsonValue) -> JsonValue:
    """`value` as the team masks personal data (`ops_pii.masked`)."""
    return cast(JsonValue, _masked_json(value))


def _masked_text(text: str) -> str:
    return str(masked(text))


def _key(piece: str) -> str:
    return piece.strip(_ENDS)


class _Page:
    """What one page hides: each piece of text the rule masked, with what is shown in its place."""

    def __init__(self) -> None:
        self.hidden: dict[str, str] = {}

    def read(self, text: str) -> None:
        """Notes the pieces of `text` the rule hides, read with the context `text` itself carries."""
        shown = _masked_text(text)
        if shown == text:
            return
        before, after = text.split("\n"), shown.split("\n")
        # Line by line where the rule kept the lines, so a long page is compared in short runs.
        pairs = zip(before, after, strict=True) if len(before) == len(after) else [(text, shown)]
        for was, now in pairs:
            if was != now:
                self._compare(was.split(), now.split())

    def _compare(self, was: Sequence[str], now: Sequence[str]) -> None:
        if len(was) > _RUN:
            # Aligning costs more than the square of a line's words. A mark holds no word of the text, so a piece the
            # rule took stands less often in the masked line than in the read one.
            for piece in Counter(was) - Counter(now):
                self.hide(piece, HIDDEN_TEXT)
            return
        for tag, i1, i2, j1, j2 in SequenceMatcher(None, was, now, autojunk=False).get_opcodes():
            if tag == "equal" or i1 == i2:
                continue
            put = now[j1:j2]
            whole = " ".join(put) or HIDDEN_TEXT
            for n, piece in enumerate(was[i1:i2]):
                self.hide(piece, put[n] if len(put) == i2 - i1 else whole)

    def hide(self, text: str, shown: str) -> None:
        """Every piece of `text` is shown as `shown` on this page from now on."""
        for piece in text.split():
            if key := _key(piece):
                self.hidden[key] = shown

    def show(self, text: str) -> str:
        """`text` masked on its own, then with every piece the page hides replaced."""
        return _PIECE.sub(lambda m: self.hidden.get(_key(m.group()), m.group()), _masked_text(text))


def _named(label: str, text: str) -> str | None:
    """What a table cell shows under `label` (its row's first cell or its column's header) when the label names
    personal data, as a field of that name is masked; None when it shows as read. A cell that is itself such a label
    ("Tax ID" beside "Account no" in a header row) is no value."""
    if not text or not label or field_kind(label) is None or field_kind(text) is not None:
        return None
    shown = json_object(masked({label: text})).get(label)
    return shown if isinstance(shown, str) and shown != text else None


def _cells_named(page: _Page, cells: Sequence[Json]) -> dict[int, str]:
    """The cells of one table that a label masks, by position in `cells`, each noted on the page."""
    at = {(required(c, "row", int), required(c, "col", int)): str(c.get("text") or "") for c in cells}
    if not at:
        return {}
    top, left = min(row for row, _ in at), min(col for _, col in at)
    named: dict[int, str] = {}
    for i, c in enumerate(cells):
        row, col, text = required(c, "row", int), required(c, "col", int), str(c.get("text") or "")
        shown = _named(at.get((row, left), ""), text) if col > left else None
        if shown is None:
            # The column's header is the nearest label above the cell: a title row may stand over the header row.
            above = (at.get((r, col), "") for r in range(row - 1, top - 1, -1))
            shown = _named(next((label for label in above if field_kind(label) is not None), ""), text)
        if shown is not None:
            named[i] = shown
            page.hide(text, shown)
    return named


def _texts(rows: Iterable[Json]) -> list[str]:
    return [str(r.get("text") or "") for r in rows]


def _list(node: Json, key: str) -> list[Json]:
    """The objects `node` lists under `key`; an item that is not one reads as an empty object, so the count stays."""
    return [json_object(item) for item in json_list(node.get(key))]


def _caption(block: Json) -> str:
    """A table's caption: text of the page that is in no line and not in the page's text."""
    found = block.get("caption")
    return found if isinstance(found, str) else ""


def _blocks_read(page: _Page, blocks: Sequence[Json], *, context: str) -> list[dict[int, str]]:
    """Notes on the page what `blocks` hide: their text, lines, cells and captions, and `context`, the page's text in
    reading order, which carries a label on one line and its value on the next. Answers each block's cells that a
    label masks, for `_blocks_shown`."""
    named = [_cells_named(page, _list(b, "cells")) for b in blocks]
    page.read(context)
    for b in blocks:
        for text in (*_texts([b]), *_texts(_list(b, "lines")), *_texts(_list(b, "cells")), _caption(b)):
            page.read(text)
    return named


def _blocks_shown(page: _Page, blocks: Sequence[Json], named: Sequence[dict[int, str]]) -> list[Json]:
    """`blocks` of one page with their text, lines, cells and captions masked, once the whole page is read."""
    out: list[Json] = []
    for b, labelled in zip(blocks, named, strict=True):
        shown: Json = {**b, "text": page.show(str(b.get("text") or ""))}
        if _caption(b):
            shown["caption"] = page.show(_caption(b))
        if "lines" in b:
            shown["lines"] = [{**line, "text": page.show(str(line.get("text") or ""))} for line in _list(b, "lines")]
        if "cells" in b and b["cells"] is not None:
            shown["cells"] = [
                {**c, "text": labelled.get(i) or page.show(str(c.get("text") or ""))}
                for i, c in enumerate(_list(b, "cells"))
            ]
        out.append(shown)
    return out


def _fields_shown(page: _Page, fields: Sequence[Json]) -> list[Json]:
    """Form fields with each value masked as a field of its name, and what that hid noted on the page."""
    out: list[Json] = []
    for f in fields:
        value = f.get("value")
        seen = json_object(masked({"name": f.get("name"), "value": value})).get("value")
        if isinstance(value, str) and isinstance(seen, str) and seen != value:
            page.hide(value, seen)
        out.append({**f, "value": seen})
    return out


def _words_read(page: _Page, words: Iterable[Json]) -> None:
    """Notes what `words` of one page hide, read as runs in their order: a word no block, line or cell holds (a
    table's caption in a layout, which carries no caption) is masked by the words beside it."""
    before: tuple[str, ...] = ()
    for run in batched(_texts(words), _RUN - _OVERLAP):
        page.read(" ".join((*before, *run)))
        before = run[-_OVERLAP:]


def _words_shown(page: _Page, words: Sequence[Json]) -> JsonList:
    return [{**w, "text": page.show(str(w.get("text") or ""))} for w in words]


def _page_shown(read: Json, page: _Page) -> Json:
    fields = _fields_shown(page, _list(read, "formFields"))
    text = str(read.get("text") or "")
    named = _blocks_read(page, _list(read, "blocks"), context=text)
    _words_read(page, _list(read, "words"))
    out: Json = {**read, "text": page.show(text)}
    if "blocks" in read:
        # A table's sheet is a name the file gave it: text of the file, masked as the page's text is.
        out["blocks"] = [
            {**b, "sheet": page.show(sheet)} if isinstance(sheet := b.get("sheet"), str) else b
            for b in _blocks_shown(page, _list(read, "blocks"), named)
        ]
    if "words" in read:
        out["words"] = _words_shown(page, _list(read, "words"))
    if "formFields" in read:
        # After the blocks, so a value the page's text hides is hidden in a field of any name too.
        out["formFields"] = [
            {
                **f,
                "value": page.show(value) if isinstance(value := f.get("value"), str) else value,
                # A form field's name is the file's own text too.
                **({"name": page.show(name)} if isinstance(name := f.get("name"), str) else {}),
            }
            for f in fields
        ]
    return out


def masked_reading(answer: Json, *, one_page: bool = False) -> Json:
    """A reading answer (`Readings.get`, `Readings.ask`) with every page's text, blocks, lines, cells, words and form
    field values masked, each sheet's and form field's name with them, and the title, author and warnings its file's
    facts carry. A copy: `answer` is left as it is. An answer
    with no pages yet (queued, reading, failed, none) carries nothing read and comes back the same."""
    out: Json = dict(answer)
    read: list[_Page] = []
    if isinstance(answer.get("pages"), list):
        pages = _list(answer, "pages")
        read = [_Page() for _ in pages]
        out["pages"] = [_page_shown(p, page) for p, page in zip(pages, read, strict=True)]
    if isinstance(facts := answer.get("facts"), dict):
        seen = dict(facts)
        for key in ("title", "author"):
            if isinstance(found := seen.get(key), str):
                seen[key] = _masked_text(found)
        if isinstance(warnings := seen.get("warnings"), list):
            # A warning can repeat a name of the file (a sheet's), so it loses what any page hides. With `one_page`
            # the other pages, which may be what hides the name, are not here to judge by: each is hidden whole.
            seen["warnings"] = [
                HIDDEN_TEXT if one_page else _shown_by(read, w) if isinstance(w, str) else w for w in warnings
            ]
        out["facts"] = seen
    return out


def _shown_by(pages: Sequence[_Page], text: str) -> str:
    """`text` about the whole file, masked on its own and without what any of its pages hides."""
    for page in pages:
        text = page.show(text)
    return _masked_text(text)


def masked_layout(layout: Layout) -> Layout:
    """A layout (`layout_of`), whole or one page of it, with every block, cell and word masked page by page. A copy."""
    blocks_of: dict[int, list[LayoutBlockShape]] = {}
    words_of: dict[int, list[LayoutWordShape]] = {}
    for b in layout["blocks"]:
        blocks_of.setdefault(b["page"], []).append(b)
    for w in layout["words"]:
        words_of.setdefault(w["page"], []).append(w)
    pages: dict[int, _Page] = {}
    shown: dict[str, Json] = {}
    for number in {*blocks_of, *words_of}:
        page = pages[number] = _Page()
        found = [json_object(b) for b in blocks_of.get(number, [])]
        named = _blocks_read(page, found, context="\n".join(str(b["text"]) for b in found))
        _words_read(page, [json_object(w) for w in words_of.get(number, [])])
        for seen in _blocks_shown(page, found, named):
            shown[str(seen["id"])] = seen
    blocks = [cast(LayoutBlockShape, shown[b["id"]]) for b in layout["blocks"]]
    words: list[LayoutWordShape] = [{**w, "text": pages[w["page"]].show(w["text"])} for w in layout["words"]]
    return {**layout, "blocks": blocks, "words": words}


type Mark = Literal["show", "field", "raw", "text", "blank", "hide"]

ANCHOR_HIDDEN = (
    "An anchor here is how a hidden word of the page is shown, not text to save. "
    "Leave the templates out to keep them as they are, or ask someone who may see real values."
)
# The types whose value is what its field asks for: a number belongs in a field of one of them.
_VALUE_TYPES = frozenset({"number", "money", "rate", "date", "boolean", "enum"})
# Fewer digits than this together are a count, a day or a unit, not such a number.
_SHORTEST = 4
_WORD = re.compile(r"\w+")
_YEAR = re.compile(r"(?:19|20)\d\d")

_SHOW: Mark = "show"
_FIELD: Mark = "field"
_RAW: Mark = "raw"
_TEXT: Mark = "text"
_BLANK: Mark = "blank"
_HIDE: Mark = "hide"


def _marks(model: str, mark: Mark, paths: str) -> dict[str, Mark]:
    """`mark` for each of `paths` (parted by spaces) under `model`."""
    return {f"{model}.{path}": mark for path in paths.split()}


_ERROR = "code message details[] cause tries"
_CLASSIFICATION = "typeId name confidence needsReview floor"
# `fields` and `checks` are the definitions the team's builder saved, shown whole.
_VERSION = (
    "version fields many reviewBelow dateOrder checks pageImages readingTier instructions offerAt note createdBy "
    "createdAt"
)
_SAMPLE = "id fileId name addedBy addedAt"
# A layout template, saved or drafted: an anchor's text is words of a page; a zone names a saved field and its box.
_TEMPLATE_SHOWN = "id pages[].page pages[].anchors[].box pages[].anchors[].required pages[].zones"
_TEMPLATE_HIDDEN = "pages[].anchors[].text"

# Every place an answer can hold something, by its path from the answer's model (`[]` each item of a list, `{}` each
# value of an object keyed by a field's key), and what a reader of masked values gets there: `show` as it is (ids,
# codes, counts, the product's sentences, the team's own names), `field` masked as the field its path names, `raw` (the
# words a value was read from) as `field`, its numbers blanked too unless they were accepted as the value, `text`
# (the document's or the model's words on a field) hidden whole where the document type protects a field and masked by
# pattern elsewhere, `blank` (words with no field to judge by) masked by pattern and with its numbers blanked, `hide`
# HIDDEN_TEXT. A mark covers everything under its path. A path with no mark is left out of the answer. What a place
# shows depends on that place and the document type, never on another value of the answer.
MARKS: Mapping[str, Mark] = {
    # One field's answer as `ops_extract.result` scores it: a leaf, a group (`fields`) or a list (`rows`). Listed once
    # and read wherever a cell stands (`_CELLS`).
    **_marks("Cell", _SHOW, "confidence needsReview status located source rejected blocks boxes corrected confirmed"),
    **_marks("Cell", _SHOW, "emptyRequired citation.page citation.fileId rows[].page"),
    **_marks("Cell", _FIELD, "value"),
    **_marks("Cell", _RAW, "extractedValue"),
    **_marks("Cell", _TEXT, "citation.quote reason struck rows[].quote"),
    **_marks("Extraction", _SHOW, "id revision fileId status outcome count needsReview[] floor schema pages"),
    **_marks("Extraction", _SHOW, "valuesHidden readPages pagesRead[] partial path templateId imageRefused"),
    **_marks("Extraction", _SHOW, "rereadTokens{} warnings[] records[].needsReview[]"),
    **_marks("Extraction.imageCalls[]", _SHOW, "step pages[] images alias"),
    **_marks("Extraction.readingTier", _SHOW, "asked used reason pages[].page pages[].reader pages[].missed"),
    **_marks("Extraction.summary", _SHOW, "counts{} checksFailed[] rows{}"),
    **_marks("Extraction.documentType", _SHOW, "id version name"),
    **_marks("Extraction.reason", _SHOW, _ERROR),
    **_marks("Extraction.error", _SHOW, _ERROR),
    **_marks("Extraction.classification", _SHOW, _CLASSIFICATION),
    **_marks("Extraction.templateMiss", _SHOW, "templateId score"),
    **_marks("Extraction.corrections[]", _SHOW, "field action record originalConfidence correctedBy correctedAt"),
    **_marks("Extraction.corrections[]", _FIELD, "original corrected"),
    **_marks("Extraction", _FIELD, "records[].values{}"),
    **_marks("Extraction", _RAW, "reads{}.first reads{}.second reads{}.judge"),
    **_marks("Extraction", _TEXT, "reads{}.doubts[]"),
    **_marks("Extraction", _BLANK, "classification.reason"),
    # A full-text read's pages and text and a proposal are a file's or the model's words with no field to judge by.
    **_marks("Extraction", _HIDE, "pages[] text proposal templateMiss.missingAnchors[]"),
    **_marks("Classification", _SHOW, _CLASSIFICATION),
    **_marks("Classification", _BLANK, "reason"),
    **_marks("Split", _SHOW, "id revision fileId status current pageCount askedBy askedAt finishedAt"),
    **_marks("Split", _SHOW, "error.code error.message"),
    **_marks("Split.segments[]", _SHOW, "id typeId pages[] confidence readState extractionId"),
    **_marks("Split.segments[]", _BLANK, "quote"),
    # A value its reader gets masked is left out before the answer is made (`split_differences`).
    **_marks("SplitDifferences", _SHOW, "splitId revision current documentsRead"),
    **_marks("SplitDifferences.differences[]", _SHOW, "field label masked"),
    **_marks("SplitDifferences.differences[].values[]", _SHOW, "segmentId typeId page value"),
    **_marks("DocumentType", _SHOW, "id name description latestVersion team createdBy createdAt hiddenSamples canEdit"),
    **_marks("DocumentType.versions[]", _SHOW, _VERSION),
    **_marks("DocumentType.versions[].templates[]", _SHOW, _TEMPLATE_SHOWN),
    **_marks("DocumentType.versions[].templates[]", _HIDE, _TEMPLATE_HIDDEN),
    **_marks("DocumentType.samples[]", _SHOW, _SAMPLE),
    **_marks("DocumentType.samples[]", _FIELD, "expected"),
    **_marks("DocumentTypeVersion", _SHOW, _VERSION),
    **_marks("DocumentTypeVersion.templates[]", _SHOW, _TEMPLATE_SHOWN),
    **_marks("DocumentTypeVersion.templates[]", _HIDE, _TEMPLATE_HIDDEN),
    **_marks("Sample", _SHOW, _SAMPLE),
    **_marks("Sample", _FIELD, "expected"),
    **_marks("DocumentTypeExample", _SHOW, "id field extractionId record correctedBy createdAt"),
    **_marks("DocumentTypeExample", _HIDE, "line value"),
    # Its corrections are hidden before the prompt is written (`DocumentTypes.prompt`).
    **_marks("DocumentTypePrompt", _SHOW, "typeId version system user answerSchema examples hiddenExamples"),
    # A person who reads masked values is answered no record of a try at all (`Tries.get`).
    **_marks("DocumentTypeTry", _SHOW, "id typeId status hiddenFiles valuesHidden askedBy askedAt finishedAt estimate"),
    **_marks("DocumentTypeTry.files[]", _SHOW, "fileId name status error extractionId changedValues"),
    **_marks("DocumentTypeTry.files[]", _SHOW, "records[].fields{}.changed"),
    **_marks("DocumentTypeTry.counts", _SHOW, "files read notRead firstReads changedFiles changedValues"),
    **_marks("DocumentTypeTry.files[]", _HIDE, "records[].fields{}.value records[].fields{}.stored"),
    **_marks("TemplateSuggestion", _SHOW, "valuesHidden"),
    **_marks("TemplateSuggestion.template", _SHOW, _TEMPLATE_SHOWN),
    **_marks("TemplateSuggestion.template", _HIDE, _TEMPLATE_HIDDEN),
    **_marks("TemplateSuggestion.checks[]", _SHOW, "extractionId matched fields{}.match"),
    **_marks("TemplateSuggestion.checks[]", _HIDE, "missingAnchors fields{}.expected fields{}.got"),
    **_marks("TestRun", _SHOW, "id typeId version status samples askedBy askedAt hiddenSamples error errorMessage"),
    **_marks("TestRun.result", _SHOW, "accuracy fields{}.matches fields{}.misses fields{}.accuracy"),
    **_marks("TestRun.result.samples[]", _SHOW, "sampleId name extractionId status path templateId fields{}[].match"),
    **_marks("TestRun.result.samples[]", _FIELD, "fields{}[].got fields{}[].expected"),
}
# Where a cell stands: read on as `Cell`, at any depth of groups and rows.
_CELLS = ("Extraction.fields{}", "Extraction.records[].fields{}", "Cell.fields{}", "Cell.rows[].cells{}")
# Objects keyed by a field's key or path, which names the field of everything under each value.
_READS = "Extraction.reads{}"
_KEYED = (*_CELLS, _READS, "Extraction.records[].values{}", "TestRun.result.samples[].fields{}")
# Objects whose own `field` names the field their values are of.
_NAMED = ("Extraction.corrections[]",)


def _unindexed(path: str) -> str:
    """`path` with each `[...]` taken out."""
    *closed, rest = path.split("]")
    return "".join(part.split("[", 1)[0] if "[" in part else f"{part}]" for part in closed) + rest


def _resolved(path: str) -> str:
    """`path` with every place a cell stands read as `Cell`: `Extraction.fields{}.fields{}.value` is `Cell.value`."""
    found = True
    while found:
        found = False
        for place in _CELLS:
            if path == place or path.startswith(f"{place}."):
                path, found = f"Cell{path[len(place) :]}", True
    return path


def _parent(path: str) -> str:
    if path.endswith(("[]", "{}")):
        return path[:-2]
    return path.rsplit(".", 1)[0] if "." in path else ""


def _parents(path: str) -> Iterable[str]:
    while path := _parent(path):
        yield path


# Every path the table reads into: what stands above a mark, or above a place a cell stands.
_INNER = frozenset(parent for path in (*MARKS, *_CELLS) for parent in _parents(path))


def mark_of(path: str) -> Mark | None:
    """The mark of the answer path `path`: its own, or the nearest marked path above it. None when a reader of masked
    values does not get what is there."""
    path = _resolved(path)
    return next((MARKS[p] for p in (path, *_parents(path)) if p in MARKS), None)


def _known(path: str) -> bool:
    return _resolved(path) in _INNER or mark_of(path) is not None


@dataclass(frozen=True)
class Protected:
    """What the definitions of a document type say of its fields, each by its path (`account.number`, a list's rows
    without their place)."""

    # The fields whose values are personal data by what they are called, with the name each value is masked by.
    names: Mapping[str, str]
    # The fields a number belongs in: their numbers are not blanked.
    numbered: frozenset[str] = frozenset()
    # What each choice field may hold.
    options: Mapping[str, frozenset[str]] = field(default_factory=dict[str, frozenset[str]])


def protected(versions: Sequence[Sequence[FieldDefinition]]) -> Protected:
    """What `versions` of field definitions protect. A leaf is protected when its key or its label names personal
    data, or when the keys or the labels from its group down, read together, do: `account` and `number` do, `account`
    and `balance` do not. A number belongs in a leaf by its type (`_VALUE_TYPES`) or when its key or its label ends in
    an identifier word (an invoice number), unless its key, its label or either read from its group down holds a word
    for an account, card, tax or social security number (`may_name_an_account`). A read is judged by the definitions
    it was read with; a sample and a test run, which belong to no version, by every version of their type: a field any
    version protects is protected, and a number belongs in one only where every version that has it says so."""
    names: dict[str, str] = {}
    numbered: dict[str, bool] = {}
    options: dict[str, frozenset[str]] = {}

    def read(fields: Sequence[FieldDefinition], keys: tuple[str, ...], labels: tuple[str, ...]) -> None:
        for f in fields:
            label = f.get("label")
            above, said = (*keys, f["key"]), (*labels, label if isinstance(label, str) else f["key"])
            if inner := children(f):
                read(inner, above, said)
                continue
            path = ".".join(above)
            called = (above[-1], said[-1], " ".join(above), " ".join(said))
            named = next((n for n in called if field_kind(n)), None)
            if named is not None:
                names.setdefault(path, named)
            an_id = names_an_id(above[-1]) or names_an_id(said[-1])
            holds = f.get("type") in _VALUE_TYPES or (an_id and not any(may_name_an_account(n) for n in called))
            numbered[path] = numbered.get(path, True) and holds
            if f.get("type") == "enum":
                options[path] = frozenset(str(o) for o in json_list(f.get("options")))

    for fields in versions:
        read(fields, (), ())
    return Protected(names, frozenset(path for path, holds in numbered.items() if holds), options)


# No field is protected by its name: an answer with no fields of a document type to judge by.
NO_FIELDS = Protected({})


def _hidden(value: JsonValue) -> JsonValue:
    if value is None:
        return None
    return [HIDDEN_TEXT for _ in value] if isinstance(value, list) else HIDDEN_TEXT


def _a_year(text: str) -> bool:
    """Whether `text` is a year alone, whatever marks stand around it: "(1984)" is, "19-84" and "1984 1985" are not."""
    words = _WORD.findall(text)
    return len(words) == 1 and _YEAR.fullmatch(words[0]) is not None


def _blanked(text: str) -> str:
    """`text` with each number an account, card, tax or social security number may be shown as HIDDEN_TEXT, its other
    words kept: neighbouring words that hold digits, `_SHORTEST` digits or more together, except a year alone."""
    out: list[str] = []
    at = 0
    for holds, run in groupby(_PIECE.finditer(text), key=lambda m: any(c.isdigit() for c in m.group())):
        words = [*run]
        start, end = words[0].start(), words[-1].end()
        found = text[start:end]
        if holds and sum(c.isdigit() for c in found) >= _SHORTEST and not _a_year(found):
            out += [text[at:start], HIDDEN_TEXT]
            at = end
    return "".join([*out, text[at:]])


@dataclass(frozen=True)
class _Seen:
    """One answer of a document type that protects `hidden`, as a reader of masked values gets it."""

    hidden: Protected
    # The fields of a read whose value was accepted, each by the path its readers' words are kept under.
    accepted: frozenset[str] = frozenset()

    def walk(self, path: str, value: JsonValue, field: str | None = None, *, taken: bool = False) -> JsonValue:
        """What stands at `path`, by the table: an object and a list the table reads into are read on, anything else
        gets its mark. `field` is the path of the field `value` belongs to, where it belongs to one, and `taken` says
        that field's value was accepted."""
        place = _resolved(path)
        if isinstance(value, dict) and place in _INNER:
            if f"{place}[]" in _INNER:
                # One item stored where a list of them is read.
                return self.walk(f"{path}[]", value, field)
            return self._object(path, value, field, taken=taken)
        if isinstance(value, list) and (f"{place}[]" in _INNER or f"{place}[]" in MARKS):
            return [self.walk(f"{path}[]", item, field) for item in value]
        mark = mark_of(path)
        if mark == _SHOW:
            return value
        if mark == _FIELD:
            return self._field(field or "", value)
        if mark == _RAW:
            options = self.hidden.options.get(field or "")
            return self._field(field or "", value, kept=taken and (options is None or str(value) in options))
        if mark == _TEXT and not self.hidden.names:
            return _worded(value)
        if mark == _BLANK:
            return _worded(value, blank=True)
        return _hidden(value)

    def _object(self, path: str, value: Json, field: str | None, *, taken: bool) -> Json:
        keyed = f"{path}{{}}"
        place = _resolved(keyed)
        if _resolved(path) in _NAMED and isinstance(named := value.get("field"), str):
            field = _unindexed(named)
        if place not in _INNER and place not in MARKS:
            taken = taken or (_resolved(path) == "Cell" and _took(value))
            known = {k: held for k, held in value.items() if _known(f"{path}.{k}")}
            return {k: self.walk(f"{path}.{k}", held, field, taken=taken) for k, held in known.items()}
        # Keyed by a field: each key names the field of what it holds, under the group or list it stands in.
        names = place == "Cell" or keyed in _KEYED
        out: Json = {}
        for key, held in value.items():
            inner = _unindexed(key)
            of = (f"{field}.{inner}" if field and place == "Cell" else inner) if names else field
            out[key] = self.walk(keyed, held, of, taken=keyed == _READS and key in self.accepted)
        return out

    def _field(self, path: str, value: JsonValue, *, kept: bool = True) -> JsonValue:
        """`value` of the field at `path`, each leaf under it masked as the field it is: by the name that protects
        it, else by its own key and what it holds. Where the type protects a field, a number in any other field is
        blanked too, unless a number belongs there and `value` is `kept`, as every value but refused words is."""
        if isinstance(value, dict):
            return {k: self._field(f"{path}.{k}" if path else k, v, kept=kept) for k, v in value.items()}
        if isinstance(value, list):
            return [self._field(path, v, kept=kept) for v in value]
        name = self.hidden.names.get(path) or path.rsplit(".", 1)[-1] or "value"
        shown = json_object(masked({name: value})).get(name)
        if not self.hidden.names or path in self.hidden.names or (kept and path in self.hidden.numbered):
            return shown
        if isinstance(shown, str):
            return _blanked(shown)
        return HIDDEN_TEXT if _blanked(str(shown)) != str(shown) else shown


def _worded(value: JsonValue, *, blank: bool = False) -> JsonValue:
    """A text of the document or the model masked by pattern, with `blank` its numbers blanked too."""
    if isinstance(value, list):
        return [_worded(v, blank=blank) for v in value]
    if not isinstance(value, str):
        return _hidden(value)
    return _blanked(_masked_text(value)) if blank else _masked_text(value)


def _took(cell: Json) -> bool:
    """Whether the words a cell was read from were accepted as its value: it holds one, and no person typed it."""
    return cell.get("value") is not None and not cell.get("corrected")


def _accepted(cells: JsonValue, above: str = "") -> Iterable[str]:
    """The path of each cell whose words were accepted, keyed as `reads` is: `account.number`, `lines[0].plan`."""
    if not isinstance(cells, dict):
        return
    for key, cell in cells.items():
        path = f"{above}{key}"
        if not isinstance(cell, dict):
            continue
        if _took(cell):
            yield path
        yield from _accepted(cell.get("fields"), f"{path}.")
        for n, row in enumerate(json_list(cell.get("rows"))):
            yield from _accepted(json_object(row).get("cells"), f"{path}[{n}].")


def seen(model: str, answer: Json, hidden: Protected) -> Json:
    """`answer`, an answer of the model named `model`, as a reader of masked values gets it: each place by its mark in
    MARKS, each field judged by `hidden`, and nothing the table does not name. A copy."""
    return json_object(_Seen(hidden, frozenset(_accepted(answer.get("fields")))).walk(model, answer))


# What a read with no saved document type answers a reader of masked values: which read it is, how it ended, the pages
# it read and how. No saved definition says which of its fields is personal data, so none of them is given.
ENVELOPE = ("id", "revision", "fileId", "status", "error", "readPages", "pagesRead", "readingTier")
_ERROR_ENVELOPE = ("code", "message", "cause", "tries")


def envelope(answer: Json) -> Json:
    """`answer`, a read with no saved document type, as a reader of masked values gets it (ENVELOPE), with
    `valuesHidden`. A copy."""
    out = seen("Extraction", {k: v for k, v in answer.items() if k in ENVELOPE}, NO_FIELDS)
    if isinstance(error := out.get("error"), dict):
        out["error"] = {k: v for k, v in error.items() if k in _ERROR_ENVELOPE}
    return {**out, "valuesHidden": True}


def anchor_hidden(templates: JsonValue) -> bool:
    """Whether a posted template holds an anchor whose text is exactly what a hidden anchor is shown as."""
    return any(
        json_object(a).get("text") == HIDDEN_TEXT
        for t in json_list(templates)
        for page in json_list(json_object(t).get("pages"))
        for a in json_list(json_object(page).get("anchors"))
    )
