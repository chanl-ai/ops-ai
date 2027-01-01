"""Every route of the service and every place its answers hold, each accounted for, so a person in a team that masks
personal data (the aiStepsMaskPersonalData policy) reads nothing nobody looked at.

The table of answer paths lives in the product: `ops_documents.masking.MARKS` names each path of an extraction, a
classification, a split, a document type, a version, a template suggestion, an example, a sample and a test run, with
how a masked reader gets it (`show`, `field`, `text`, `blank`, `hide`), and `masking.seen` leaves out every path the
table does not name. A new answer field gets a mark there, or a masked reader does not get it and this file fails on it
by name.

This file reads that table and holds none of its own for those answers. It walks the app's routes and each route's
declared answer model to every leaf (a string, a free-form value, and a number, a flag, a date or a code too), by its
dotted path from the model the route answers (`Split.segments[].quote`; `[]` is each item of a list, `{}` each value
of an object keyed by a field's key), and asks `masking.mark_of` for each. A free-form value (`JsonValue`, `Any`) hides
what is inside it from that walk, so `stored` makes real reads through the service (their cells built by
`ops_extract.result`), a document type with a sample and a template, a suggestion, a test run and an example, fetches
each whole as a service, and every name in them is asked for its mark as well.

What stays marked by hand here is what the product's table does not cover:

| Table | Holds |
|---|---|
| `NO_TEXT_ROUTES` | a route that cannot hold text of a document or of the model, and why |
| `MASKED_ROUTES` | a route that answers a reading or a layout, which keep their own masker, and its masking case |
| `NO_TEXT`, `MASKED` | each place those routes can carry text: why it holds none, or the masking case on it |
| `UNFILLED` | an entry of the product's table, or a place entries stand in, that no answer made here holds, and why |

Mark a path as holding no text only after reading the code that fills it. Tie one to a masking case only when that
case asserts on that path for a masked reader. A mark for a route or a path that no longer exists fails too."""

from __future__ import annotations

import importlib
import io
import re
import types
import typing
from dataclasses import dataclass, field
from typing import Any, Literal, cast, get_args, get_origin

from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import BaseModel
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas

from ops_documents import masking
from ops_identity import dev_service_signer
from ops_identity.testing import service_token
from ops_service_kit.http import ListResult

from .conftest import OPS, Make, Service
from .test_document_types import Prices, data
from .test_extractions import Floor

EXTRACTIONS = "/v1/documents/extractions"
TYPES = "/v1/document-types"
TYPE = f"{TYPES}/{{type_id}}"
COPY = "/v1/resources/{resource}/copies"

# The masking cases the hand marks name.
MARKDOWN = "test_masked_reads.test_a_team_that_sees_personal_data_masked_gets_no_page_markdown_and_is_told_why"
READING = (
    "test_masked_text_and_layout."
    "test_a_person_in_a_masking_team_reads_no_real_value_in_a_readings_text_blocks_cells_or_words"
)
LAYOUT = "test_masked_text_and_layout.test_a_person_in_a_masking_team_reads_no_real_value_from_either_layout_route"
CAPTION = "test_masked_text_and_layout.test_a_table_caption_and_its_words_are_masked_in_the_reading_and_the_layout"
NAMES = (
    "test_masked_text_and_layout."
    "test_a_person_in_a_masking_team_reads_no_personal_data_in_a_sheets_name_a_warning_or_a_form_fields_name"
)
PROPERTIES = (
    "test_masked_text_and_layout.test_a_person_in_a_masking_team_reads_no_personal_data_in_a_files_title_or_author"
)

# ── routes the product's table does not cover ──

NO_TEXT_ROUTES: dict[str, str] = {
    "GET /health": "a status and a reason word",
    "GET /health/background": "the service's own background processes and their timings",
    "GET /v1/documents/reading-cost": "fixed prices per page",
    "GET /v1/documents/readings/{file_id}/pages/{number}/image": (
        "a picture of the page, shown unmasked by decision, which the guide says"
    ),
    "POST /v1/documents/purge": "counts of what was removed",
    "GET /v1/document-types": "each type's id and the name and description its team typed",
    f"DELETE {TYPE}": "no body",
    f"DELETE {TYPE}/examples/{{example_id}}": "no body",
    f"DELETE {TYPE}/samples/{{sample_id}}": "no body",
    f"GET {TYPE}/template-offers": "read ids, a count and a hash of a layout",
    f"GET {TYPE}/versions/{{version}}/test-estimate": "counts, a model alias and prices",
    f"GET {TYPE}/try-estimate": "counts, a model alias and prices",
    f"GET {TYPE}/read-files": "ids, and file names, which Files shows every reader of the file",
    "GET /v1/templates": "the templates the installed plugins ship; no file is read",
    f"POST {COPY}": "the copy's ids; no file is read",
    f"GET {COPY}/{{copy}}/update": "the team's saved field definitions beside the template's; no file is read",
    f"POST {COPY}/{{copy}}/update": "the team's saved field definitions beside the template's; no file is read",
    f"POST {COPY}/{{copy}}/detach": "the copy's ids; no file is read",
    "GET /v1/written/{item_id}/exports": "download jobs, and the places the writer's own document still has to fill",
    "POST /v1/written/{item_id}/exports": "a download job's state; no document's words",
    "GET /v1/written/{item_id}/exports/{export_id}": "a download job's state; no document's words",
    "DELETE /v1/written/{item_id}/exports/{export_id}": "a download job's state; no document's words",
    "GET /v1/written/layouts": "the slide layouts this release ships; no document is read",
    **dict.fromkeys(
        ("GET /v1/jobs", "GET /v1/jobs/{job_id}", "POST /v1/jobs/{job_id}/retry", "POST /v1/jobs/{job_id}/cancel"),
        "the state of a reading, an extraction or a split: ids, names, times, page counts and an error by its code",
    ),
}

MASKED_ROUTES: dict[str, str] = {
    "POST /v1/documents/readings": READING,
    "GET /v1/documents/readings/{file_id}": READING,
    "POST /v1/documents/layout": LAYOUT,
    "GET /v1/documents/layout/{file_id}": LAYOUT,
}

# ── places of those routes that hold no text of a document or of the model ──

AN_ID = "an id the service or the caller's team made"
A_CODE = "a code from a fixed set"
A_SENTENCE = "a sentence the product wrote, the same for every file"
TYPED_BY_THE_TEAM = "a name or a text the team typed for its own document type"
A_PRICE = "a price or a model alias from the service's settings"
A_PLUGIN = "what an installed plugin ships about its template; no file is read"
A_COPY = "an id, a source or a date of the team's copy of a template"


def _marked(reason: str, *paths: str) -> dict[str, str]:
    return dict.fromkeys(paths, reason)


def _job(reason: str, names: str) -> dict[str, str]:
    """`reason` for each of `names` (parted by spaces) of a job, alone and in the list."""
    return _marked(reason, *(f"{at}.{name}" for at in ("JobOut", "JobsPage.data[]") for name in names.split()))


NO_TEXT: dict[str, str] = {
    **_marked(
        AN_ID,
        "FileReading.fileId",
        "FileReading.digest",
        "FileReading.renditionId",
        "FileReading.pages[].blocks[].id",
        "FileReading.pages[].blocks[].cells[].id",
        "Layout.blocks[].id",
        "Layout.blocks[].cells[].id",
        "DocumentTypeList.data[].id",
        "TemplateOffer.extractionIds[]",
        "ReadFiles.files[].fileId",
        "ReadFiles.files[].extractionId",
    ),
    **_marked(
        A_CODE,
        "FileReading.error.code",
        "FileReading.pages[].unreadCode",
        "FileReading.readingTier.pages[].missed",
        "FileReading.readerVersion",
        "FileReading.settings.language",
        "FileReading.facts.mimeType",
        "Layout.engine",
    ),
    **_marked(
        A_SENTENCE,
        "FileReading.error.message",
        "FileReading.readingTier.reason",
        "FileReading.markdownWithheld",
        "FileReading.pages[].unreadReason",
        "Layout.pages[].unreadReason",
        "FileReading.pages[].warnings[]",
    ),
    **_marked(TYPED_BY_THE_TEAM, "DocumentTypeList.data[].name", "DocumentTypeList.data[].description"),
    **_marked(A_CODE, "FileReading.readAgain.error.code", "JobsPage.unreachable[]"),
    **_marked(A_SENTENCE, "FileReading.readAgain.error.message"),
    **_job(AN_ID, "id subject.id teamId startedBy.id"),
    **_job(A_CODE, "subject.kind progress.unit error.code"),
    **_job("the sentence the service keeps for the error's code (jobs_routes.SENTENCES)", "error.message"),
    **_job("a time the service noted", "queuedAt startedAt finishedAt nextTryAt"),
    **_job("the name of a person or a team, from platform-service", "startedBy.name teamName"),
    **_job("the file's name, which Files shows every reader of the file", "subject.name"),
    "FileReading.facts.filename": "the file's name as its uploader gave it, which Files shows every reader of the file",
    "ReadFiles.files[].name": "the file's name, which Files shows every reader of the file",
    **_marked("a date the file's own properties hold", "FileReading.facts.created", "FileReading.facts.modified"),
    **_marked(
        A_PRICE,
        "ReadingCost.tiers[].perPage",
        "TestEstimate.alias",
        "TestEstimate.estimatedCost",
        "TestEstimate.maxCost",
        "TryEstimate.alias",
        "TryEstimate.estimatedCost",
        "TryEstimate.maxCost",
    ),
    "TemplateOffer.fingerprint": "a hash",
    **_marked(AN_ID, "Export.exportId", "ExportChoices.exports[].exportId"),
    **_marked(A_CODE, "Export.error.code", "ExportChoices.exports[].error.code", "ExportChoices.formats[].code"),
    **_marked(
        A_SENTENCE, "Export.error.message", "ExportChoices.exports[].error.message", "ExportChoices.formats[].reason"
    ),
    **_marked(
        "the service's own name for a background process and what it does",
        "BackgroundHealthOut.processes[].key",
        "BackgroundHealthOut.processes[].service",
        "BackgroundHealthOut.processes[].title",
        "BackgroundHealthOut.processes[].does",
    ),
    **_marked(
        "a place the writer's own document still has to fill, by its name, words, table or part; only its writer is "
        "answered",
        "ExportChoices.toFill.items[].name",
        "ExportChoices.toFill.items[].words",
        "ExportChoices.toFill.items[].table",
        "ExportChoices.toFill.items[].pieceId",
        "ExportChoices.toFill.items[].pieceIds[]",
    ),
    **_marked(
        "a slide layout this release ships, the same for every person",
        "Layouts.data[].id",
        "Layouts.data[].name",
        "Layouts.data[].slots[].id",
        "Layouts.data[].slots[].kinds[]",
        "Layouts.data[].slots[].wideWithout",
    ),
    "BackgroundHealthOut.processes[].lastError": (
        "the shared service kit's error of a background loop on the health route, not a read of a document; outside "
        "this service's masking"
    ),
    **_marked(
        A_PLUGIN,
        "TemplateView.source",
        "TemplateView.plugin.id",
        "TemplateView.plugin.title",
        "TemplateView.plugin.version",
        "TemplateView.id",
        "TemplateView.title",
        "TemplateView.requires.tools[]",
        "TemplateView.requires.bind[]{}",
        "TemplateView.requires.resources[]",
        "TemplateView.addCell.area",
        "TemplateView.addCell.action",
        "TemplateView.removeCell.area",
        "TemplateView.removeCell.action",
        "Installation.needs[]{}",
    ),
    **_marked(
        A_COPY,
        *(
            f"{root}.{name}"
            for root in ("TemplateView.copy", "Installation.copy", "UpdateReview.copy", "CopyRef")
            for name in ("id", "recordId", "source", "templateId", "detachedAt")
        ),
    ),
    **_marked(
        "a saved field definition of the team's type or of the plugin's template, its key and its digests",
        "UpdateReview.fields[].field",
        "UpdateReview.fields[].label",
        "UpdateReview.fields[].yours",
        "UpdateReview.fields[].template",
        "UpdateReview.expect.digest",
        "UpdateReview.expect.recordDigest",
        "UpdateReview.changes[]",
        "UpdateReview.edits[]",
    ),
}

# ── places of a reading and a layout that a masking case asserts on for a masked reader ──

MASKED: dict[str, str] = {
    **dict.fromkeys(
        (
            "FileReading.pages[].text",
            "FileReading.pages[].blocks[].text",
            "FileReading.pages[].blocks[].lines[].text",
            "FileReading.pages[].blocks[].cells[].text",
            "FileReading.pages[].words[].text",
            "FileReading.pages[].formFields[].value",
        ),
        READING,
    ),
    "FileReading.pages[].blocks[].caption": CAPTION,
    "FileReading.pages[].markdown": MARKDOWN,
    **dict.fromkeys(
        ("FileReading.pages[].blocks[].sheet", "FileReading.pages[].formFields[].name", "FileReading.facts.warnings[]"),
        NAMES,
    ),
    **dict.fromkeys(("FileReading.facts.title", "FileReading.facts.author"), PROPERTIES),
    **dict.fromkeys(("Layout.blocks[].text", "Layout.blocks[].cells[].text", "Layout.words[].text"), LAYOUT),
}

# ── entries of the product's table, or places they stand in, that no answer made by `stored` holds ──

UNFILLED: dict[str, str] = {
    "Extraction.pages[]": "the pages of a read in an older form; no route makes one",
    "TemplateSuggestion.template.pages[].anchors[].required": (
        "an anchor a page may lack (ops_extract/shapes.py:89), which a saved template can hold; a draft "
        "(ops_extract/templates.py:354, `suggest`) sets it on none"
    ),
}

# ── the walk of the declared answer models ──

# What a leaf of an answer model is: a free-form value, a string, or anything else (a number, a flag, a date, a code).
Kind = Literal["free", "str", "other"]
Places = dict[str, Kind]
_WIDER: dict[Kind, int] = {"other": 0, "str": 1, "free": 2}
# The kinds that can carry a document's or the model's text.
TEXT: tuple[Kind, ...] = ("free", "str")


def _is(model: Any, base: type[BaseModel]) -> bool:
    return isinstance(model, type) and issubclass(model, base)


def _free(annotation: Any) -> bool:
    """Whether a value of this type may be any JSON: `Any`, or the named `JsonValue`."""
    return annotation is Any or isinstance(annotation, typing.TypeAliasType)


def _note(out: Places, at: str, kind: Kind) -> None:
    """A place that may be one of several kinds (`str | int`) is the one that can hold the most."""
    if at not in out or _WIDER[kind] > _WIDER[out[at]]:
        out[at] = kind


def _walk(annotation: Any, at: str, inside: frozenset[type], out: Places) -> None:
    """Notes in `out` each leaf under `at` with its kind."""
    origin = get_origin(annotation)
    if _free(annotation):
        _note(out, at, "free")
    elif annotation is str:
        _note(out, at, "str")
    elif annotation is None or annotation is type(None):
        return
    elif origin is typing.Annotated:
        _walk(get_args(annotation)[0], at, inside, out)
    elif origin in (typing.Union, types.UnionType):
        for one in get_args(annotation):
            _walk(one, at, inside, out)
    elif origin in (list, tuple, set, frozenset):
        for one in get_args(annotation):
            _walk(one, f"{at}[]", inside, out)
    elif origin is dict:
        value = get_args(annotation)[1]
        # An object of free-form values is one free-form place; an object of typed values is walked by value.
        _walk(value, at if _free(value) else f"{at}{{}}", inside, out)
    elif _is(annotation, BaseModel):
        model = cast(type[BaseModel], annotation)
        if model not in inside:
            for name, found in model.model_fields.items():
                _walk(found.annotation, f"{at}.{found.alias or name}", inside | {model}, out)
    else:
        _note(out, at, "other")


def _answered(model: Any, out: Places, around: Places) -> None:
    """Walks what a route answers, each path starting at the model the caller reads: the envelope, a bare list and
    the shared list page are stepped through, so one model reads the same on every route that answers it. What the
    envelope or the page holds beside its data is noted in `around`."""
    origin = get_origin(model)
    if origin in (typing.Union, types.UnionType, list):
        for one in get_args(model):
            _answered(one, out, around)
    elif _is(model, BaseModel):
        fields = cast(type[BaseModel], model).model_fields
        generic: Any = getattr(model, "__pydantic_generic_metadata__", {}).get("origin")
        if {"success", "data"} <= set(fields) or generic is ListResult:
            for name, found in fields.items():
                if name == "data":
                    _answered(found.annotation, out, around)
                else:
                    _walk(found.annotation, f"{model.__name__}.{found.alias or name}", frozenset(), around)
        else:
            _walk(model, model.__name__, frozenset(), out)


def root(path: str) -> str:
    """The answer model a path starts at."""
    return re.split(r"[.\[{]", path, maxsplit=1)[0]


@dataclass
class Routes:
    """Each route of the app with the leaves of the model it answers, and with the places that can carry text which
    its envelope or list page holds beside that model."""

    answers: dict[str, Places] = field(default_factory=dict[str, Places])
    around: dict[str, Places] = field(default_factory=dict[str, Places])

    def places(self) -> Places:
        """Every leaf of every answer model, by path."""
        return {path: kind for held in self.answers.values() for path, kind in held.items()}

    def by_hand(self, covered: frozenset[str]) -> Places:
        """The places that can carry text and that the product's table does not cover."""
        beside = {path: kind for held in self.around.values() for path, kind in held.items()}
        return {
            path: kind
            for path, kind in {**self.places(), **beside}.items()
            if kind in TEXT and (path in beside or root(path) not in covered)
        }

    def answering(self, path: str) -> str:
        """The routes that answer `path`, for a failure to name."""
        first, *more = sorted(r for r, held in {**self.around, **self.answers}.items() if path in held) or ["no route"]
        return f"(answered by {first}{f' and {len(more)} more' if more else ''})"


def table(app: FastAPI) -> Routes:
    routes = Routes()
    for ctx in iter_route_contexts(app.routes):
        route = ctx.original_route
        if not isinstance(route, APIRoute):
            continue
        places: Places = {}
        around: Places = {}
        _answered(route.response_model, places, around)
        for method in sorted(ctx.methods or ()):
            routes.answers[f"{method} {ctx.path_format}"] = places
            routes.around[f"{method} {ctx.path_format}"] = around
    return routes


# A field's cell, which the product's table lists once under this name and reuses wherever a cell stands.
CELL = "Cell"


def covered() -> frozenset[str]:
    """The answer models the product's table covers: each model a path of it starts at."""
    return frozenset(root(path) for path in masking.MARKS) - {CELL}


def of_the_table(routes: Routes) -> Places:
    """The leaves of every answer model the product's table covers."""
    return {path: kind for path, kind in routes.places().items() if root(path) in covered()}


def missing_cases(marks: dict[str, str]) -> list[str]:
    """Each mark whose masking case is not a test of the suite."""
    lost: list[str] = []
    for marked, case in marks.items():
        module, _, name = case.partition(".")
        try:
            found: Any = getattr(importlib.import_module(f"{__package__}.{module}"), name, None)
        except ImportError:
            found = None
        if not callable(found) or not name.startswith("test_"):
            lost.append(f"no such masking case: {case}, named for {marked}")
    return lost


def both(first: dict[str, str], second: dict[str, str]) -> list[str]:
    return [f"marked twice, as holding no text and as masked: {key}" for key in sorted(set(first) & set(second))]


def below(path: str, place: str) -> bool:
    """Whether `path` is inside the place `place`."""
    return path.startswith(place) and path[len(place) : len(place) + 1] in (".", "[", "{")


# ── real answers: what the free-form places hold ──

# An object under one of these names is keyed by a field's key, so each of its values reads `{}`.
BY_FIELD_KEY = ("fields", "cells", "values", "reads")
# Where a cell stands in a read: at each key of its fields, of a record's, of a group's and of a row's cells.
_A_CELL = re.compile(r"\.(?:fields|cells)\{\}")

# Lettered ids no pattern finds, and a number one does.
OLD_ID, NEW_ID, HELD_ID = "BUS-7781", "BUS-9902", "BUS-4410"
SSN_FIRST, SSN_SECOND, SSN_JUDGE, SSN_OWNER = "123-45-6789", "987-65-4321", "555-12-3456", "222-33-4444"
HOLDER = "Dana Reyes"

# An account's record: a value printed after its crossed-out old one, a number two readers read differently, a group
# and a list of rows.
ACCOUNT: dict[str, Any] = {
    "id": "zq_account",
    "name": "Zq account",
    "fields": [
        {"key": "account_number", "label": "Account number", "type": "text"},
        {"key": "payer_ssn", "label": "Payer SSN", "type": "text"},
        {
            "key": "holder",
            "label": "Holder",
            "type": "group",
            "fields": [
                {"key": "name", "label": "Name", "type": "text"},
                {"key": "account_number", "label": "Account number", "type": "text"},
            ],
        },
        {
            "key": "owners",
            "label": "Owners",
            "type": "list",
            "fields": [
                {"key": "name", "label": "Name", "type": "text"},
                {"key": "ssn", "label": "SSN", "type": "text"},
            ],
        },
        # A value that breaks its field's pattern is rejected, and a required list the page has no row of is empty.
        {"key": "code", "label": "Code", "type": "text", "pattern": "ZQ-[0-9]+"},
        {
            "key": "charges",
            "label": "Charges",
            "type": "list",
            "required": True,
            "fields": [{"key": "amount", "label": "Amount", "type": "number"}],
        },
    ],
}
ACCOUNT_PAGE = "\n".join(
    [
        f"Account number ~~{OLD_ID}~~ {NEW_ID}",
        f"Payer SSN {SSN_FIRST}",
        f"Spouse SSN {SSN_SECOND}",
        f"Co-payer SSN {SSN_JUDGE}",
        f"Holder {HOLDER}",
        f"Held account {HELD_ID}",
        f"Owner A Osei {SSN_OWNER}",
        "Code QX-17",
    ]
)

# A ledger: one record per line.
LEDGER: dict[str, Any] = {
    "id": "zq_ledger",
    "name": "Zq ledger",
    "many": True,
    "fields": [
        {"key": "ref", "label": "Reference", "type": "text"},
        {"key": "total", "label": "Total", "type": "number"},
    ],
}
LEDGER_PAGE = "Ref ZQ-1 total 10.5\nRef ZQ-2 total 20.5"

# A visit's record, printed as a form: a template is drafted from one read of it.
VISIT: dict[str, Any] = {
    "id": "zq_visit",
    "name": "Zq visit",
    "fields": [
        {"key": "visit", "label": "Visit", "type": "text"},
        {"key": "plan", "label": "Plan", "type": "text"},
    ],
}
VISIT_VALUES = {"visit": "Follow-up", "plan": "Gold"}
Line = tuple[float, float, str]
VISIT_LINES: list[Line] = [(72, 0, "Visit"), (300, 0, "Follow-up"), (72, 32, "Plan"), (300, 32, "Gold")]
OTHER_LINES: list[Line] = [(72, 300, "Remittance"), (300, 300, "Follow-up")]

# What the model proposes for a file of no saved type.
PROPOSAL: dict[str, Any] = {
    "name": "Account record",
    "fields": [
        {"key": "payer", "label": "Payer", "type": "text", "description": "Who pays"},
        {"key": "tier", "label": "Tier", "type": "enum", "options": ["Gold", "Silver"]},
    ],
}


Json = dict[str, Any]


def leaf(value: Any, quote: str) -> dict[str, Any]:
    return {"value": value, "quote": quote, "page": 1}


def first_read(ssn: str, line: str) -> dict[str, Any]:
    """Every field any of the types asks for, as one reader answers it."""
    return {
        "account_number": leaf(f"{OLD_ID} {NEW_ID}", NEW_ID),
        "payer_ssn": leaf(ssn, line),
        "holder": {"name": leaf(HOLDER, f"Holder {HOLDER}"), "account_number": leaf(HELD_ID, HELD_ID)},
        "owners": {
            "rows": [{"quote": f"Owner A Osei {SSN_OWNER}", "page": 1, "cells": {"name": "A Osei", "ssn": SSN_OWNER}}]
        },
        "code": leaf("QX-17", "Code QX-17"),
        "charges": {"rows": []},
        "payer": leaf(HOLDER, f"Holder {HOLDER}"),
        "tier": leaf("Gold", "Gold"),
        **{key: leaf(value, value) for key, value in VISIT_VALUES.items()},
    }


RECORDS: list[dict[str, Any]] = [
    {"ref": leaf("ZQ-1", "Ref ZQ-1"), "total": leaf(10.5, "total 10.5")},
    {"ref": leaf("ZQ-2", "Ref ZQ-2"), "total": leaf(20.5, "total 20.5")},
]


class Reads:
    """models-service at its edge: a proposal when asked for one, the records of a read of several, and each field
    asked for as its reader answers it. The two readers differ on the payer's number, so the judge settles it, with
    the number's label left on."""

    def __init__(self) -> None:
        self.first = first_read(SSN_FIRST, f"Payer SSN {SSN_FIRST}")
        self.by_step = {
            "extract:second": first_read(SSN_SECOND, f"Spouse SSN {SSN_SECOND}"),
            "extract:judge": first_read(f"SSN {SSN_JUDGE}", f"Co-payer SSN {SSN_JUDGE}"),
        }

    async def structured(self, system: str, user: str, schema: dict[str, Any], *, step: str = "", **kwargs: Any) -> Any:
        asked: dict[str, Any] = schema["properties"]
        if set(asked) == {"name", "fields"}:
            return PROPOSAL
        if "records" in asked:
            return {"records": RECORDS}
        return {key: value for key, value in self.by_step.get(step, self.first).items() if key in asked}


def printed(lines: list[Line]) -> bytes:
    """A one-page PDF with each line at its place under a title."""
    buf = io.BytesIO()
    canvas = Canvas(buf, pagesize=LETTER, invariant=1)
    canvas.setFont("Helvetica-Bold", 16)
    canvas.drawString(72, LETTER[1] - 70, "VISIT RECORD")
    canvas.setFont("Helvetica", 12)
    for x, down, line in lines:
        canvas.drawString(x, LETTER[1] - 130 - down, line)
    canvas.showPage()
    canvas.save()
    return buf.getvalue()


def optional_anchor(template: Json) -> Json:
    """`template` with its last anchor one a page may lack."""
    pages: list[Json] = [dict(page) for page in template["pages"]]
    anchors: list[Json] = pages[-1]["anchors"]
    pages[-1]["anchors"] = [*anchors[:-1], {**anchors[-1], "required": False}]
    return {**template, "pages": pages}


def a_step(s: Service) -> dict[str, str]:
    """A workflow step's service token for the team: a service is answered whole, whatever the team masks."""
    token = service_token(
        dev_service_signer(), service="agents", audience="documents", tenant_id=s.tenant,
        scopes=["documents:view", "documents:run", "documents:edit"], team_id="team_ops",
    )  # fmt: skip
    return {"Authorization": f"Bearer {token}"}


# Real answers by the model each is an answer of.
Stored = dict[str, list[Json]]


async def stored(make: Make) -> Stored:
    """Answers made through the service and fetched whole, as a service: a read of a saved type with a crossed-out
    value, two readers and a judge, a group, a list and a correction; a read of several records; a read that proposes
    its fields; reads of a type with a template, one from its zones and one of a page the template does not match; and
    that type with its sample, its versions, the suggestion its template came from, a finished test run, the
    examples a correction left and the prompt that carries them; and a try of a version, as it starts and once it read
    a file beside its stored read and failed on one no reader opens."""
    s = make(Reads(), Floor(0.5), Prices(), second_opinion=True)
    reads: list[str] = []
    async with s.client as c:
        step = a_step(s)

        async def read(body: bytes, name: str, mime: str = "text/plain", **asked: Any) -> Json:
            fid = await s.stored(body, name=name, mime=mime)
            done: Json = data(await c.post(EXTRACTIONS, json={"fileId": fid, **asked}, headers=OPS))
            assert done["status"] == "done", done
            reads.append(str(done["id"]))
            return done

        async def whole(url: str) -> Any:
            return data(await c.get(url, headers=step))

        for kind in (ACCOUNT, LEDGER, VISIT):
            data(await c.post(TYPES, json=kind, headers=OPS), 201)
        account = await read(ACCOUNT_PAGE.encode(), "account.txt", documentTypeId=ACCOUNT["id"])
        # The judge left the label on the number; a person takes it off, which the line it is printed on shows, so the
        # correction is kept as an example of the type.
        fixed = {"value": SSN_JUDGE, "revision": account["revision"]}
        base = f"{EXTRACTIONS}/{account['id']}"
        corrected: Json = data(await c.patch(f"{base}/fields/payer_ssn", json=fixed, headers=OPS))
        kept = {"paths": ["holder.name"], "revision": corrected["revision"]}
        data(await c.post(f"{base}/confirm", json=kept, headers=OPS))
        await read(LEDGER_PAGE.encode(), "ledger.txt", documentTypeId=LEDGER["id"])
        await read(ACCOUNT_PAGE.encode(), "unknown.txt", read="propose")

        visit = f"{TYPES}/{VISIT['id']}"
        form = printed(VISIT_LINES)
        drawn = await read(form, "visit.pdf", "application/pdf", documentTypeId=VISIT["id"])
        suggestion: Json = data(
            await c.post(f"{visit}/templates/suggest", json={"extractionIds": [drawn["id"]]}, headers=step)
        )
        # The same draft checked against a read of another page too, whose anchors that page lacks.
        other = await read(printed(OTHER_LINES), "unlike.pdf", "application/pdf", documentTypeId=VISIT["id"])
        both_reads = {"extractionIds": [drawn["id"], other["id"]]}
        checked: Json = data(await c.post(f"{visit}/templates/suggest", json=both_reads, headers=step))
        saved = {"fields": VISIT["fields"], "templates": [optional_anchor(suggestion["template"])]}
        version: Json = data(await c.post(f"{visit}/versions", json=saved, headers=OPS), 201)
        await read(form, "visit-again.pdf", "application/pdf", documentTypeId=VISIT["id"])
        await read(printed(OTHER_LINES), "other.pdf", "application/pdf", documentTypeId=VISIT["id"])
        sample = {"fileId": await s.stored(form, name="sample.pdf", mime="application/pdf"), "expected": VISIT_VALUES}
        data(await c.post(f"{visit}/samples", json=sample, headers=OPS), 201)
        run: Json = data(await c.post(f"{visit}/versions/{version['version']}/test-runs", headers=OPS), 202)
        await s.types.drain()
        broken = await s.stored(b"%PDF-1.4 not a pdf", name="broken.pdf", mime="application/pdf")
        tries = f"{TYPES}/{ACCOUNT['id']}/tries"
        trial = {"version": {"fields": ACCOUNT["fields"]}, "fileIds": [account["fileId"], broken]}
        started: Json = data(await c.post(tries, json=trial, headers=step), 202)
        await s.extractor.drain()
        tried: Json = await whole(f"{tries}/{started['id']}")
        assert [(f["status"], len(f["records"])) for f in tried["files"]] == [("done", 1), ("unreadable", 0)], tried
        return {
            "Extraction": [await whole(f"{EXTRACTIONS}/{eid}") for eid in reads],
            "TemplateSuggestion": [suggestion, checked],
            "DocumentType": [await whole(visit)],
            "DocumentTypeVersion": [await whole(f"{visit}/versions/{version['version']}")],
            "TestRun": [await whole(f"{visit}/test-runs/{run['id']}")],
            "DocumentTypeExample": await whole(f"{TYPES}/{ACCOUNT['id']}/examples"),
            "DocumentTypePrompt": [await whole(f"{TYPES}/{ACCOUNT['id']}/versions/1/prompt")],
            "DocumentTypeTry": [started, tried],
        }


@dataclass
class Read:
    """What a walk of real answers found: every path it reached, each name with no mark, each object or list it found
    empty with no mark, and each it found holding something."""

    reached: set[str] = field(default_factory=set[str])
    unmarked: set[str] = field(default_factory=set[str])
    empty: set[str] = field(default_factory=set[str])
    filled: set[str] = field(default_factory=set[str])

    def never_filled(self) -> set[str]:
        return self.empty - self.filled


def _read(node: Any, at: str, keyed: frozenset[str], out: Read) -> None:
    """Asks the product's table for the mark of `at` and, where it has none, of each path under it. A mark stands for
    everything below it."""
    out.reached.add(at)
    if masking.mark_of(at) is not None:
        return
    if isinstance(node, dict):
        held = cast(Json, node)
        each = f"{at}{{}}"
        if masking.mark_of(each) is not None:
            out.reached.add(each)
        elif not held:
            out.empty.add(at)
        else:
            out.filled.add(at)
            by_key = at in keyed or at.rsplit(".", 1)[-1] in BY_FIELD_KEY
            for key, value in held.items():
                _read(value, each if by_key else f"{at}.{key}", keyed, out)
    elif isinstance(node, list):
        items = cast(list[Any], node)
        each = f"{at}[]"
        if items:
            out.filled.add(at)
        elif masking.mark_of(each) is not None:
            # An empty list whose items the table marks: the mark is found, though no item is.
            out.reached.add(each)
        else:
            out.empty.add(at)
        for item in items:
            _read(item, each, keyed, out)
    else:
        out.unmarked.add(at)


def read_of(answers: Stored, places: Places) -> Read:
    """Every real answer walked from its model's name. An object the declared model keys by a field's key (or by any
    key of its own, such as a status) reads `{}`, as it does in the declared paths."""
    keyed = frozenset(path[: at.start()] for path in places for at in re.finditer(r"\{\}", path))
    out = Read()
    for model, found in answers.items():
        assert found, f"no answer of {model} was made, so nothing inside one is checked"
        for answer in found:
            _read(answer, model, keyed, out)
    return out


def as_cells(path: str) -> set[str]:
    """`path` of a read as the table names it where a cell stands: `Extraction.fields{}.rows[].cells{}.value` is
    `Cell.rows[].cells{}.value` and `Cell.value`."""
    if root(path) != "Extraction":
        return set()
    return {f"{CELL}{path[at.end() :]}" for at in _A_CELL.finditer(path)}


# ── the checks ──


def test_every_route_holds_no_document_text_or_answers_a_model_the_table_marks(make: Make) -> None:
    routes = table(make().app)
    by_hand = {**NO_TEXT_ROUTES, **MASKED_ROUTES}
    wrong: list[str] = []
    for route, held in sorted(routes.answers.items()):
        roots = {root(path) for path in held}
        in_table = bool(roots) and roots <= covered()
        if route in by_hand and roots & covered():
            wrong.append(f"marked by hand, and its answer is in the product's table, which is one too many: {route}")
        elif route not in by_hand and not in_table:
            wrong.append(f"unlisted route: {route} (answers {sorted(roots - covered()) or 'no model'})")
    wrong += [f"a mark for a route the app no longer has: {r}" for r in sorted(by_hand) if r not in routes.answers]
    wrong += both(NO_TEXT_ROUTES, MASKED_ROUTES) + missing_cases(MASKED_ROUTES)
    assert not wrong, (
        "each route answers a model the product's table marks (masking.MARKS), or is marked here as holding no "
        "document text (NO_TEXT_ROUTES) or as a reading or a layout with its masking case (MASKED_ROUTES):\n"
        + "\n".join(wrong)
    )


def test_every_leaf_of_an_answer_model_has_a_mark_in_the_products_table(make: Make) -> None:
    routes = table(make().app)
    listed = list(masking.MARKS)
    wrong: list[str] = []
    for path, kind in sorted(of_the_table(routes).items()):
        if masking.mark_of(path) is not None:
            continue
        # A free-form place is known by a mark of its own, by the paths the table lists inside it, or by the cell
        # that stands at each of its keys.
        inside = kind == "free" and (
            any(below(key, path) for key in listed) or masking.mark_of(f"{path}{{}}.value") is not None
        )
        if not inside:
            wrong.append(f"no mark: {path} {routes.answering(path)}")
    assert not wrong, (
        "a masked reader is not given a path the product's table (masking.MARKS) does not name; give each of these "
        "a mark there:\n" + "\n".join(wrong)
    )


def test_only_a_string_or_a_free_form_value_is_hidden(make: Make) -> None:
    routes = table(make().app)
    wrong = [
        f"blanked or hidden, and it is a number, a flag, a date or a code: {path} {routes.answering(path)}"
        for path, kind in sorted(of_the_table(routes).items())
        if kind not in TEXT and masking.mark_of(path) in ("blank", "hide")
    ]
    assert not wrong, (
        "what is hidden is shown as a text in its place, which only a string or a free-form value can be:\n"
        + "\n".join(wrong)
    )


def test_every_place_the_table_does_not_cover_holds_no_text_or_has_a_masking_case(make: Make) -> None:
    routes = table(make().app)
    places = routes.by_hand(covered())
    marks = {**NO_TEXT, **MASKED}
    wrong = [f"unlisted path: {path} {routes.answering(path)}" for path in sorted(places) if path not in marks]
    wrong += [f"a mark for a path no answer has: {path}" for path in sorted(marks) if path not in places]
    wrong += both(NO_TEXT, MASKED) + missing_cases(MASKED)
    assert not wrong, (
        "each place a reading, a layout or a route with no document text can carry text is marked as holding none of "
        "a document's or the model's (NO_TEXT) or tied to the masking case that asserts on it (MASKED):\n"
        + "\n".join(wrong)
    )


async def test_every_name_in_a_real_answer_has_a_mark_in_the_products_table(make: Make) -> None:
    places = of_the_table(table(make().app))
    found = read_of(await stored(make), places)
    wrong = [f"no mark: {path}" for path in sorted(found.unmarked)]
    wrong += [
        f"no mark, and empty in every answer made here, so nothing in it was checked: {path}"
        for path in sorted(found.never_filled())
    ]
    assert not wrong, (
        "a real answer holds a name the product's table (masking.MARKS) does not, so a masked reader is not given "
        "it; give each a mark there (a cell's under Cell):\n" + "\n".join(wrong)
    )


async def test_every_entry_of_the_products_table_is_a_path_an_answer_has(make: Make) -> None:
    places = of_the_table(table(make().app))
    found = read_of(await stored(make), places)
    known = set(places) | found.reached | {cell for path in found.reached for cell in as_cells(path)}
    listed = sorted(masking.MARKS)

    def under(path: str, entry: str) -> bool:
        return path == entry or below(path, entry)

    unfilled = [entry for entry in UNFILLED if not any(under(path, entry) for path in known - set(places))]
    wrong = [
        f"a mark for a path no answer has: {key}"
        for key in listed
        if key not in known and not any(under(key, entry) for entry in unfilled)
    ]
    wrong += [
        f"UNFILLED names what the table has no mark at or in: {entry}"
        for entry in UNFILLED
        if not any(under(key, entry) for key in listed)
    ]
    wrong += [f"UNFILLED names what an answer made here holds: {entry}" for entry in UNFILLED if entry not in unfilled]
    assert not wrong, (
        "each entry of the product's table (masking.MARKS) is a path of a declared answer model or of a real answer "
        "made here:\n" + "\n".join(wrong)
    )


CLASSIFIED: Json = {
    "typeId": "zq_account",
    "name": "Zq account",
    "confidence": 0.9,
    "reason": "It is headed as an account record.",
    "needsReview": False,
    "floor": 0.5,
}


def test_a_masked_reader_is_not_given_a_key_the_table_does_not_name() -> None:
    got = masking.seen("Classification", {**CLASSIFIED, "somethingNew": "x"}, masking.protected([]))
    assert set(got) == set(CLASSIFIED), (
        f"a masked reader gets each key of a classification the table marks and no other: {sorted(got)}"
    )
