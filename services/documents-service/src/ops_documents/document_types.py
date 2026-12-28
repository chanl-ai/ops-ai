# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Document types: a schema a team defines once, versions and tests, so workflows and agents read with one
tested set of fields instead of a copy each.

A type belongs to a team. Saving its fields makes an immutable version n+1; an extraction names the type and a version
(the newest when none) and its answer says which version it read. A sample is one of the team's files with the values
it should read, kept in Files by a `test_set` reference while the sample names it. Testing a version runs every sample
(at most `MAX_TEST_SAMPLES`) through the extraction API, as a task with its status on its row, and compares each field
with its expected value after the checks' own normalisation, so "3,250.00" read for an expected 3250 is a match. A
test spends model calls on each sample, so its estimate (calls and cost from the alias's price) is offered first."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol, TypedDict, cast

from ops_contracts.field_values import DATE_ORDERS, DEFAULT_DATE_ORDER, normalise
from ops_documents import masking
from ops_documents.errors import CreateNotAllowedError, DocumentTypeMissingError, InvalidRequestError, StateError
from ops_documents.extraction import (
    ALIAS,
    FAST,
    FIELD,
    PATH_FORM,
    PATH_TEMPLATE,
    TEMPLATE,
    Extractor,
    ResolvedVersion,
    fields_of,
    first_ask,
    no_placeholder,
    request_of,
)
from ops_documents.files import Files, Who
from ops_documents.pending import Pending
from ops_documents.readings import READING_PROCESS
from ops_documents.store.document_types import (
    SINGLE,
    DocumentTypesStore,
    ExampleRow,
    FieldCompared,
    FieldScore,
    NameTakenError,
    SampleCompared,
    SampleRow,
    TestResult,
    TestRow,
    TypeRow,
    VersionOptions,
    VersionRow,
)
from ops_documents.store.extractions import ExtractionRow
from ops_extract import boxes, rules, shapes, templates
from ops_extract.checks import fold
from ops_extract.shapes import FieldDefinition, Template
from ops_identity import ServiceCallError, ServiceClient, ServiceUnreachable
from ops_service_kit.http import Json, JsonList, JsonValue, PageJSON
from ops_service_kit.listing import ListParams
from ops_service_kit.logging import get_logger
from ops_service_kit.model_calls import FALLBACK_ALIAS
from ops_service_kit.narrow import a_list, an_object, entries, json_list, json_object, required
from ops_service_kit.settings import Settings
from ops_store import background, isolation

log = get_logger("ops_documents.document_types")

MAX_TEST_SAMPLES = 20
# What one extraction call is assumed to spend, for the estimate before a test: a few pages in, the fields out.
TOKENS_IN_PER_CALL = 4000
TOKENS_OUT_PER_CALL = 600
# Stands for the document in a prompt shown with none.
DOCUMENT_HERE = "[the text of the page, then every other page of the document the same way]"
_ID = re.compile(r"[a-z][a-z0-9_]{2,63}")
# A failed test run keeps one of these codes, never the exception's text: that text can quote the page or the model's
# reply, which a person who lost the file may not read. The words come from the code, so every viewer reads the same.
TEST_FAILED = "failed"
TEST_FAILURES: dict[str, str] = {TEST_FAILED: "The test run did not finish. Try it again."}

__all__ = ["MAX_TEST_SAMPLES", "DocumentTypes", "ModelsPrices", "NameTakenError", "Prices"]


# What reads spent, by where it was measured (the type's own reads, the tenant's) and then by reading level.
Measured = list[tuple[str, dict[str | None, tuple[float, float]]]]


class Prices(Protocol):
    async def price(self, alias: str, *, tenant: str) -> tuple[Decimal, Decimal] | None:
        """(input, output) price per million tokens of the alias's current version; None when unknown."""
        ...


class AliasPrice(TypedDict):
    """The fields of models-service's alias row a price reads."""

    inputPerMillion: str
    outputPerMillion: str


class AliasPage(TypedDict):
    data: list[AliasPrice]


@dataclass
class ModelsPrices:
    """An alias's price from models-service (its alias versions), for a test's estimate; `extract` falls back to
    `default` while unbound, as extractions do. None when models-service cannot say."""

    client: ServiceClient

    async def price(self, alias: str, *, tenant: str) -> tuple[Decimal, Decimal] | None:
        for name in dict.fromkeys((alias, FALLBACK_ALIAS)):
            try:
                # models-service refuses a service token that names no tenant (401), which read as "no price". The
                # alias list answers each alias's serving version, which its versions list may hold past page one.
                page = await self.client.request("GET", "/v1/models/aliases", params={"ids": name}, tenant=tenant)
            except (ServiceCallError, ServiceUnreachable):
                return None
            current = cast(AliasPage, page)["data"]
            if current:
                return Decimal(str(current[0]["inputPerMillion"])), Decimal(str(current[0]["outputPerMillion"]))
        return None


def carried(template: Json, keys: set[str]) -> Json:
    """A template carried to a new version: valid while every field its zones read is still there, else flagged. It
    is read as posted input, since the new version's `templates.problems` refuses one that is wrongly shaped."""
    read = {
        str(an_object(z, "a zone")["field"])
        for p in entries(template.get("pages"))
        for z in entries(an_object(p, "a template page").get("zones"))
    }
    kept = {k: v for k, v in template.items() if k != templates.NEEDS_REBUILD}
    return kept if read <= keys else {**kept, templates.NEEDS_REBUILD: True}


def dated(fields: list[Json], order: str | None) -> list[Json]:
    """The version's fields with its date order on each date field, inside groups and lists too, so reading and
    scoring agree on 03/04/2026."""
    out: list[Json] = []
    for f in fields:
        one: Json = dict(f)
        if f.get("type") == "date":
            one["dateOrder"] = order or DEFAULT_DATE_ORDER
        elif f.get("type") in shapes.CONTAINERS and isinstance(inner := f.get("fields"), list):
            one["fields"] = [*dated([json_object(c) for c in inner if isinstance(c, dict)], order)]
        out.append(one)
    return out


def from_schema(body: Json) -> Json:
    """The body with `fieldsFrom.jsonSchema` made into fields (`shapes.from_json_schema`), every refused keyword named
    by its JSON Pointer in one refusal; a body with fields is as it was."""
    given = body.get("fieldsFrom")
    if not isinstance(given, dict):
        return body
    fields, problems = shapes.from_json_schema(given.get("jsonSchema"))
    if problems:
        raise InvalidRequestError("the JSON Schema cannot be read as fields: " + "; ".join(problems))
    return {**{k: v for k, v in body.items() if k != "fieldsFrom"}, "fields": fields}


class TypeSummary(TypedDict):
    """A type as the list answers it (`DocumentTypeRow`)."""

    id: str
    name: str
    description: str | None
    latestVersion: int


class Suggestion(TypedDict):
    """A draft template and how it reads each of the reads it was drawn from (`suggest_template`)."""

    template: Template
    checks: list[Json]


class TemplateOffer(TypedDict):
    """Reads of a type sharing one layout no template reads yet (`template_offers`)."""

    fingerprint: str
    extractionIds: list[str]
    count: int


class TypePage(TypedDict):
    """A page of the team's types (`DocumentTypeList`)."""

    data: list[TypeSummary]
    pagination: PageJSON
    facets: dict[str, dict[str, int]]
    canCreate: bool


def may_show_pages(who: Who, *, asked: bool) -> None:
    """The one refusal for page images, which leave for the model provider: asking for them, on a read or a type
    version, needs documents.manage (`manages`, from can())."""
    if asked and not who.manages:
        raise CreateNotAllowedError("Showing the model page images needs someone who manages the team's documents.")


def tier_of(page_images: bool | None) -> str | None:
    """A version's reading tier from its column: true accurate, false fast, null the team's default."""
    return None if page_images is None else ("accurate" if page_images else "fast")


def tier_column(body: Json) -> bool | None:
    """The column a version's asked tier is kept in: readingTier, else its deprecated alias pageImages (true means
    accurate), else null, which reads the team's default."""
    tier = body.get("readingTier")
    if tier is not None:
        return tier == "accurate"
    shown = body.get("pageImages")
    return None if shown is None else bool(shown)


def protected_by(found: Json) -> masking.Protected:
    """What the versions of the document type `found` protect, all of them: a sample and a test run belong to no one
    version, so a field any version names as personal data is masked."""
    return masking.protected(
        [[FIELD(f) for f in entries(json_object(v).get("fields"))] for v in json_list(found.get("versions"))]
    )


def _version_view(v: VersionRow) -> Json:
    return {
        "version": v.version,
        "fields": [*v.fields],
        "many": v.many,
        "reviewBelow": v.review_below,
        "dateOrder": v.date_order or DEFAULT_DATE_ORDER,
        "templates": [*(v.templates or [])],
        "checks": [*(v.checks or [])],
        # The deprecated alias of readingTier: true when the version reads accurate.
        "pageImages": bool(v.page_images),
        "readingTier": tier_of(v.page_images),
        "instructions": v.instructions,
        "offerAt": v.offer_at or DEFAULT_OFFER_AT,
        "note": v.note,
        "createdBy": v.created_by,
        "createdAt": v.created_at.isoformat(),
    }


def _sample_view(s: SampleRow) -> Json:
    return {
        "id": s.id,
        "fileId": s.file_id,
        "name": s.name,
        "expected": s.expected,
        "addedBy": s.added_by,
        "addedAt": s.added_at.isoformat(),
    }


def _test_view(t: TestRow) -> Json:
    out: Json = {
        "id": t.id,
        "typeId": t.type_id,
        "version": t.version,
        "status": t.status,
        "samples": t.samples,
        "askedBy": t.asked_by,
        "askedAt": t.asked_at.isoformat(),
        # The results left out of result.samples because their file is one the caller may not read (get_test).
        "hiddenSamples": 0,
    }
    if t.result is not None:
        out["result"] = t.result
    if t.error:
        # A run an older release stored kept the exception's text, so a value that is not a known code reads as the
        # generic one: the stored text is never shown.
        code = t.error if t.error in TEST_FAILURES else TEST_FAILED
        out["error"] = code
        out["errorMessage"] = TEST_FAILURES[code]
    return out


def _resolved(name: str, found: VersionRow) -> ResolvedVersion:
    """A version as an extraction reads with it."""
    return {
        "id": found.type_id,
        "name": name,
        "version": found.version,
        "fields": dated(found.fields, found.date_order),
        "many": found.many,
        "reviewBelow": found.review_below,
        "dateOrder": found.date_order or DEFAULT_DATE_ORDER,
        # The templates extraction tries; one flagged for a rebuild reads a field the version lacks.
        "templates": [t for t in found.templates or [] if not t.get(templates.NEEDS_REBUILD)],
        "allTemplates": found.templates or [],
        "checks": found.checks or [],
        "pageImages": bool(found.page_images),
        "readingTier": tier_of(found.page_images),
        "instructions": found.instructions,
        "offerAt": found.offer_at or DEFAULT_OFFER_AT,
    }


def example_view(e: ExampleRow) -> Json:
    """An example as a read is given it and a person sees it: its record's position, or none for a read of one."""
    return {
        "id": e.id,
        "field": e.field,
        "line": e.line,
        "value": e.value,
        "extractionId": e.extraction_id,
        "record": None if e.record == SINGLE else e.record,
        "correctedBy": e.corrected_by,
        "createdAt": e.created_at.isoformat(),
    }


def matches(f: FieldDefinition, expected: Any, got: Any) -> bool:
    """A read value against the expected one, both normalised as the checks normalise a field (numbers, money,
    dates), and text compared folded (case, quotes, runs of space)."""
    want, _ = normalise(f, expected) if expected is not None else (None, 0.0)
    if want is None:
        want = expected
    if isinstance(want, str) and isinstance(got, str):
        return fold(want) == fold(got)
    return want == got


@dataclass
class DocumentTypes:
    store: DocumentTypesStore
    files: Files
    extractor: Extractor
    prices: Prices | None = None
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    _pending: Pending = field(default_factory=Pending)

    # ── types and versions ──

    @staticmethod
    def _may_write(who: Who, *, adding: bool = False) -> None:
        """Changing a type is documents.edit; adding one is documents.create too, which the roles grid keeps from
        viewers, who keep the team's types but add none."""
        if not who.edits or (adding and not who.creates):
            verb = "add" if adding else "change"
            raise CreateNotAllowedError(f"Your role in this team cannot {verb} document types.")

    def may_change(self, who: Who) -> None:
        """Refuses a role that cannot change the team's document types, before a route changes anything."""
        self._may_write(who)

    async def create(self, who: Who, body: Json) -> Json:
        self._may_write(who, adding=True)
        # An id that is not a string fails the call, as matching it did.
        type_id = required(body, "id", str) if body.get("id") else f"dt_{uuid.uuid4().hex[:12]}"
        if not _ID.fullmatch(type_id) and not type_id.startswith("dt_"):
            raise InvalidRequestError("id is 3 to 64 lowercase letters, digits and underscores, starting with a letter")
        name = str(body.get("name") or "").strip()
        if not name:
            raise InvalidRequestError("a document type has a name")
        version = self._checked(from_schema(body))
        self._may_show_pages(who, version, held=False)
        now = self.clock()
        await self.store.create(
            {
                "tenant_id": who.tenant_id,
                "id": type_id,
                "team": who.team,
                "name": name[:200],
                "description": body.get("description"),
                "created_by": who.actor,
                "created_at": now,
            },
            {**version, "created_by": who.actor, "created_at": now},
        )
        found = await self.get(who, type_id)
        assert found is not None
        return found

    def _checked(self, body: Json, *, carried_forward: bool = False) -> VersionOptions:
        """The version's fields and options, checked as an extraction request checks them. Only a template this service
        carried forward may be flagged needsRebuild: a posted flag is dropped, so a posted zone naming a field the
        version lacks is refused rather than saved unchecked."""
        request = request_of(
            {"fields": body.get("fields"), "many": body.get("many"), "reviewBelow": body.get("reviewBelow")}
        )
        order = body.get("dateOrder") or DEFAULT_DATE_ORDER
        if order not in DATE_ORDERS:
            raise InvalidRequestError("dateOrder is MDY (month first) or DMY (day first)")
        offer_at = body.get("offerAt") or DEFAULT_OFFER_AT
        if isinstance(offer_at, bool) or not isinstance(offer_at, int) or offer_at < MIN_OFFER_AT:
            raise InvalidRequestError(f"offerAt is a whole number of reads, at least {MIN_OFFER_AT}")
        given: JsonValue = body.get("templates") or []
        layouts: JsonList = json_list(given)
        if not carried_forward:
            # A template that is not an object is kept as it is, so `problems` refuses it by name.
            layouts = [
                {k: v for k, v in t.items() if k != templates.NEEDS_REBUILD} if isinstance(t, dict) else t
                for t in layouts
            ]
        if layouts and request["many"]:
            raise InvalidRequestError("templates read one record; a type reading several takes the model path")
        asked = fields_of(request)
        keys = {f["key"] for f in asked}
        if found := templates.problems(layouts if isinstance(given, list) else given, keys):
            raise InvalidRequestError("; ".join(found[:5]))
        held_checks: JsonValue = body.get("checks") or []
        checks: JsonList = json_list(held_checks)
        # A check names leaves by path, a list's rows as `[*]`; a running balance names the list itself.
        leaves = shapes.leaves(asked)
        types = {p: str(f.get("type") or "text") for p, f in leaves}
        lists = {p[: i + 3] for p in types for i in range(len(p)) if p.startswith("[*]", i)}
        paths = {*types, *lists}
        if found := rules.problems(held_checks, paths, types):
            raise InvalidRequestError("; ".join(found[:5]))
        return {
            "fields": a_list(request["fields"], "fields"),
            "many": bool(request["many"]),
            "review_below": request["reviewBelow"],
            "date_order": order,
            "templates": layouts,
            "checks": checks,
            "page_images": tier_column(body),
            "instructions": note if isinstance(note := body.get("instructions"), str) and note.strip() else None,
            "offer_at": offer_at,
            "note": body.get("note"),
        }

    @staticmethod
    def _may_show_pages(who: Who, version: VersionOptions, *, held: bool) -> None:
        """Page images leave for the model provider: turning them on needs documents.manage; a version keeping
        what the one before held, or turning them off, needs only documents.edit."""
        may_show_pages(who, asked=bool(version["page_images"]) and not held)

    def _next(self, who: Who, body: Json, latest: ResolvedVersion) -> VersionOptions:
        """The version `body` asks for, checked: what it leaves out carries forward from the latest one."""
        body = from_schema(body)
        keys = {str(an_object(f, "a field")["key"]) for f in entries(body.get("fields"))}
        carried_forward = body.get("templates") is None
        if carried_forward:
            # Templates a person saved are not lost to a new version that does not name them: each is carried forward,
            # and one reading a field the new version no longer has is flagged for a rebuild and never matched.
            saved = latest["allTemplates"]
            body = {**body, "templates": [carried(t, keys) for t in saved]}
        if body.get("checks") is None:
            # Checks carry forward too; one naming a field the new version lacks is dropped, since it cannot run.
            held = latest["checks"]
            body = {**body, "checks": [c for c in held if rules.roots(c) <= keys]}
        if "readingTier" not in body and body.get("pageImages") is None:
            # A null tier reads the team's default, so only one left out carries forward.
            body = {**body, "readingTier": latest["readingTier"]}
        if body.get("instructions") is None:
            body = {**body, "instructions": latest["instructions"]}
        if body.get("offerAt") is None:
            body = {**body, "offerAt": latest["offerAt"]}
        # Going back to the defaults here would read 03/04/2026 as another day, or one record of several, unasked.
        if body.get("dateOrder") is None:
            body = {**body, "dateOrder": latest["dateOrder"]}
        if body.get("many") is None:
            body = {**body, "many": latest["many"]}
        # A null review level clears it, so only one left out carries forward.
        if "reviewBelow" not in body:
            body = {**body, "reviewBelow": latest["reviewBelow"]}
        version = self._checked(body, carried_forward=carried_forward)
        self._may_show_pages(who, version, held=bool(latest["pageImages"]))
        return version

    async def draft(self, who: Who, type_id: str, body: Json) -> ResolvedVersion | None:
        """The version `add_version` would save from `body`, as a read uses it, with nothing saved."""
        try:
            latest = await self.resolve(who, type_id, None)
        except DocumentTypeMissingError:
            return None
        row = VersionRow.model_validate(
            {
                **self._next(who, body, latest),
                "tenant_id": who.tenant_id,
                "type_id": type_id,
                "team": who.team,
                "version": latest["version"] + 1,
                "created_by": who.actor,
                "created_at": self.clock(),
            }
        )
        return _resolved(latest["name"], row)

    async def add_version(self, who: Who, type_id: str, body: Json) -> Json | None:
        self._may_write(who)
        if await self._own(who, type_id) is None:
            return None
        version = self._next(who, body, await self.resolve(who, type_id, None))
        n = await self.store.add_version(type_id, {**version, "created_by": who.actor, "created_at": self.clock()})
        found = await self.store.version(type_id, n)
        assert found is not None
        return _version_view(found)

    async def release_samples(self, who: Who, found: Json) -> None:
        """Lets go of every file the samples of a type (`get`) keep, before the type is deleted: the delete drops the
        samples' rows, and nothing could name the files to release afterwards. A call files-service refuses leaves the
        type as it is, and a second delete releases the rest."""
        self._may_write(who)
        for sample in entries(found["samples"]):
            row = an_object(sample, "a sample")
            await self.files.release(who, str(row["fileId"]), ref_id=str(row["id"]))

    async def delete(self, who: Who, type_id: str) -> bool:
        """Deletes the team's type. Whoever keeps the team's document types (documents.edit) removes one too, so a
        member who may add a type may take it away again."""
        self._may_write(who)
        return await self.store.delete(who.team, type_id)

    async def get_version(self, who: Who, type_id: str, version: int) -> Json | None:
        if await self._own(who, type_id) is None:
            return None
        found = await self.store.version(type_id, version)
        return _version_view(found) if found is not None else None

    async def _own(self, who: Who, type_id: str) -> TypeRow | None:
        row = await self.store.get(type_id)
        return row if row is not None and row.team == who.team else None

    async def get(self, who: Who, type_id: str) -> Json | None:
        row = await self._own(who, type_id)
        if row is None:
            return None
        versions = await self.store.versions(type_id)
        samples = await self.store.samples(type_id)
        return {
            "id": row.id,
            "name": row.name,
            "description": row.description,
            "team": row.team,
            "latestVersion": row.latest_version,
            "createdBy": row.created_by,
            "createdAt": row.created_at.isoformat(),
            "versions": [_version_view(v) for v in versions],
            "samples": [_sample_view(s) for s in samples],
            "hiddenSamples": 0,
            "canEdit": who.edits,
        }

    async def shown(self, who: Who, type_id: str) -> Json | None:
        """The type as `who` sees it: each sample from a file they may not read left out whole (its file name, id and
        expected values come from that file) and counted in hiddenSamples. The rows are read in one transaction,
        closed before Files is asked."""
        async with isolation.request_transaction():
            found = await self.get(who, type_id)
        if found is None:
            return None
        samples = [an_object(s, "a sample") for s in a_list(found["samples"], "samples")]
        hidden = await self.files.unreadable(who, (str(s["fileId"]) for s in samples))
        kept: list[JsonValue] = [s for s in samples if s["fileId"] not in hidden]
        return {**found, "samples": kept, "hiddenSamples": len(samples) - len(kept)}

    async def list(self, who: Who) -> list[TypeSummary]:
        return [
            {"id": r.id, "name": r.name, "description": r.description, "latestVersion": r.latest_version}
            for r in await self.store.every(who.team)
        ]

    async def page(self, who: Who, params: ListParams) -> TypePage:
        """One page of the team's types, and whether the caller may add one (the console's New type)."""
        rows, page = await self.store.list(who.team, params)
        listed = [
            TypeSummary(id=r.id, name=r.name, description=r.description, latestVersion=r.latest_version) for r in rows
        ]
        return TypePage(data=listed, pagination=page["pagination"], facets=page["facets"], canCreate=who.creates)

    async def name(self, who: Who, type_id: str) -> str | None:
        row = await self._own(who, type_id)
        return row.name if row is not None else None

    async def resolve(self, who: Who, type_id: str, version: int | None) -> ResolvedVersion:
        """The version an extraction reads with: the one asked for, or the newest. Another team's type, or a version
        it does not have, is not found."""
        # The type and its version in one transaction; inside a caller's own one, part of it.
        async with isolation.request_transaction():
            row = await self._own(who, type_id)
            if row is None:
                raise DocumentTypeMissingError(type_id)
            n = version if version is not None else row.latest_version
            found = await self.store.version(type_id, n)
        if found is None:
            raise DocumentTypeMissingError(f"{type_id} v{n}")
        return _resolved(row.name, found)

    # ── template suggestions ──

    async def _read_of(self, who: Who, type_id: str, row: ExtractionRow | None, extraction_id: str) -> templates.Read:
        if row is None or row.team != who.team:
            raise DocumentTypeMissingError(f"extraction {extraction_id}")
        if row.status != "done" or row.result is None:
            raise StateError(f"{extraction_id} is {row.status}; a suggestion reads finished reads only")
        doc_type = an_object(row.request.get("documentType") or {}, "documentType")
        if doc_type.get("id") != type_id:
            raise InvalidRequestError(f"{extraction_id} was not read as {type_id}")
        if "records" in row.result:
            raise InvalidRequestError(f"{extraction_id} reads several records; templates read one")
        layout = await self.extractor.layout_of(who, row)
        # Boxes found again from each quote with the current rules, so a read stored before a change to how boxes are
        # found (a date boxed with its label) still suggests the zone its value is printed in.
        fields: Json = {
            k: {kk: vv for kk, vv in an_object(f, f"field {k}").items() if kk not in ("boxes", "blocks")}
            for k, f in an_object(row.result.get("fields") or {}, "fields").items()
        }
        located = an_object(boxes.with_boxes({"fields": fields}, layout)["fields"], "fields")
        return templates.Read(
            layout, {k: boxes.boxes_of(an_object(f, f"field {k}").get("boxes")) for k, f in located.items()}
        )

    async def suggest_template(self, who: Who, type_id: str, extraction_ids: list[str]) -> Suggestion | None:
        """A draft template from the team's finished reads of the type, and how it reads each of them. Nothing is
        saved: a builder saves the draft as a new version, so nothing goes live on its own."""
        self._may_write(who)
        # Gate: the type, the reads and the latest version in one transaction, closed before any layout is read, which
        # reads files-service when the layout is not stored.
        async with isolation.request_transaction():
            if await self._own(who, type_id) is None:
                return None
            ids = list(dict.fromkeys(extraction_ids))
            if not 0 < len(ids) <= MAX_SUGGEST_READS:
                raise InvalidRequestError(f"extractionIds lists 1 to {MAX_SUGGEST_READS} reads")
            rows = [await self.extractor.store.get(i) for i in ids]
            version = await self.resolve(who, type_id, None)
        # Another team's read is not found before anything else is told; then each read's file is asked of Files as
        # reading it by id asks (403 or 404 from Files), so a read of a file the caller lost lends no value or check.
        for r, i in zip(rows, ids, strict=True):
            if r is None or r.team != who.team:
                raise DocumentTypeMissingError(f"extraction {i}")
        await self.files.readable_all(who, (r.file_id for r in rows if r is not None))
        reads = [await self._read_of(who, type_id, r, i) for r, i in zip(rows, ids, strict=True)]
        tid = f"tpl_{uuid.uuid4().hex[:10]}"
        draft = templates.suggest(reads, template_id=tid)
        fields = [FIELD(f) for f in version["fields"]]
        checks: list[Json] = []
        for row, read in zip(rows, reads, strict=True):
            assert row is not None and row.result is not None
            found = templates.match(draft, read.layout) if draft["pages"] else templates.Miss(tid, 0.0, [])
            check: Json = {"extractionId": row.id, "matched": isinstance(found, templates.Match)}
            if isinstance(found, templates.Match):
                answers = templates.read(draft, found, read.layout)
                saved = an_object(row.result.get("fields") or {}, "a read's fields")
                compared: Json = {}
                for f in fields:
                    key = f["key"]
                    want = an_object(saved.get(key, {}), f"field {key}").get("value")
                    got = normalise(f, json_object(answers.get(key)).get("value"))[0] if answers.get(key) else None
                    if want is not None or got is not None:
                        compared[key] = {"expected": want, "got": got, "match": matches(f, want, got)}
                check["fields"] = compared
            else:
                check["missingAnchors"] = [*found.missing]
            checks.append(check)
        return {"template": draft, "checks": checks}

    async def template_offers(self, who: Who, type_id: str) -> list[TemplateOffer] | None:
        """Groups of at least the version's offerAt checked model reads of the type that share a layout and that no
        template of the latest version reads: where suggesting a template pays. A read of a file `who` may not read is
        left out before any layout is read, as a type's samples and examples are, so a group lends no read id or count
        from such a file and a lost file never refuses the whole route."""
        store = self.extractor.store
        # The type, its version and its reads in one transaction, closed before Files is asked.
        async with isolation.request_transaction():
            if await self._own(who, type_id) is None:
                return None
            version = await self.resolve(who, type_id, None)
            recent = await store.recent_reads(who.team, type_id, last=TEMPLATE_OFFER_READS)
        current = version["templates"]
        # A form read took its values from the typed form, which a template never reads, so it is no model read.
        checked = [
            r
            for r in recent
            if (r.result or {}).get("path") not in (PATH_TEMPLATE, PATH_FORM)
            and not (r.result or {}).get("needsReview")
            and "records" not in (r.result or {})
        ]
        hidden = await self.files.unreadable(who, (r.file_id for r in checked))
        groups: dict[str, list[ExtractionRow]] = {}
        for row in checked:
            if row.file_id in hidden:
                continue
            fp = row.layout_fingerprint
            if fp is None:
                # A read saved before fingerprints were stored: its layout is read once and its fingerprint kept.
                fp = templates.fingerprint(await self._read_of(who, type_id, row, row.id))
                await store.keep_fingerprint(row.id, fp)
            groups.setdefault(fp, []).append(row)
        offers: list[TemplateOffer] = []
        for fp, members in groups.items():
            if len(members) < version["offerAt"]:
                continue
            # One layout per offered group, from the layout cache, to ask whether a current template reads it.
            layout = await self.extractor.layout_of(who, members[0])
            if any(isinstance(templates.match(TEMPLATE(t), layout), templates.Match) for t in current):
                continue
            offers.append({"fingerprint": fp, "extractionIds": [m.id for m in members], "count": len(members)})
        return sorted(offers, key=lambda o: -o["count"])

    # ── samples ──

    async def add_sample(self, who: Who, type_id: str, body: Json, *, masked: bool = False) -> Json | None:
        """A team file and the values it should read. `masked` is `sees_masked(who)`, asked by the route before this
        reads its first row: an expected value is refused as a typed value of a read is (`no_placeholder`), before
        anything is kept; the sample is answered masked, as the type's samples are."""
        self._may_write(who)
        file_id = str(body.get("fileId") or "")
        expected = body.get("expected")
        no_placeholder(who, masked, expected)
        # Gate: the type and its latest version, in one transaction closed before files-service is asked.
        async with isolation.request_transaction():
            row = await self._own(who, type_id)
            if row is None:
                return None
            latest = await self.store.version(type_id, row.latest_version)
            versions = await self.store.versions(type_id) if masked else []
        assert latest is not None
        keys = {str(f["key"]) for f in latest.fields}
        records: JsonList = expected if latest.many and isinstance(expected, list) else [expected]
        if (latest.many and not isinstance(expected, list)) or not all(isinstance(r, dict) for r in records):
            raise InvalidRequestError(
                "expected is {field: value}, or a list of them for a type reading several records"
            )
        # Every record is an object by now, so each is read as itself.
        unknown = sorted({k for r in records for k in json_object(r)} - keys)
        if unknown:
            raise InvalidRequestError(
                f"expected names fields version {latest.version} does not have: {', '.join(unknown)}"
            )
        file = await self.files.readable(who, file_id)
        sample_id = f"smp_{uuid.uuid4().hex[:12]}"
        # Files keeps the file while the sample names it (files 5.3.4).
        await self.files.keep(who, file_id, ref_id=sample_id, name=row.name)
        sample = SampleRow(
            id=sample_id,
            type_id=type_id,
            file_id=file_id,
            name=file.name,
            expected=expected,
            added_by=who.actor,
            added_at=self.clock(),
        )
        async with isolation.request_transaction():
            await self.store.add_sample(who.tenant_id, sample)
        made = _sample_view(sample)
        hidden = protected_by({"versions": [_version_view(v) for v in versions]})
        return masking.seen("Sample", made, hidden) if masked else made

    async def remove_sample(self, who: Who, type_id: str, sample_id: str) -> bool:
        self._may_write(who)
        # The sample's row goes in one transaction, committed before files-service is told to let the file go.
        async with isolation.request_transaction():
            if await self._own(who, type_id) is None:
                return False
            gone = await self.store.remove_sample(type_id, sample_id)
        if gone is None:
            return False
        await self.files.release(who, gone.file_id, ref_id=sample_id)
        return True

    # ── examples ──

    async def examples(
        self, tenant: str, team: str, type_id: str, keys: list[str], version: list[FieldDefinition]
    ) -> list[Json]:
        """What a read of the type is given: the newest few per field it asks, within the two caps. None when the
        fields of its `version` name no personal data and another version's do."""
        # Both reads in one transaction, closed before the model is asked.
        async with isolation.request_transaction():
            found = await self.store.recent_examples(
                team, type_id, keys, per_field=EXAMPLES_PER_FIELD, total=EXAMPLES_IN_ALL
            )
            if found and not masking.protected([version]).names:
                versions = await self.store.versions(type_id)
                if protected_by({"versions": [_version_view(v) for v in versions]}).names:
                    return []
        return [example_view(e) for e in found]

    async def list_examples(self, who: Who, type_id: str) -> tuple[list[Json], int] | None:
        """The type's examples in the caller's team, newest first. For a person in a team that masks personal data
        (`sees_masked`), each printed line and corrected value is hidden, as they are the document's text; the stored
        example, which reads are given, stays real. An example from a read of a file `who` may not read (or whose
        read is gone with its file) is left out, as the line and value are that file's, and counted: (examples,
        hidden). The rows are read in one transaction, closed before Files is asked."""
        async with isolation.request_transaction():
            if await self._own(who, type_id) is None:
                return None
            found = await self.store.examples(who.team, type_id)
            files = await self.extractor.store.files_of(who.team, [e.extraction_id for e in found])
        hidden = await self.files.unreadable(who, files.values())
        kept = [e for e in found if e.extraction_id in files and files[e.extraction_id] not in hidden]
        rows = [example_view(e) for e in kept]
        if await self.extractor.sees_masked(who):
            rows = [masking.seen("DocumentTypeExample", r, masking.NO_FIELDS) for r in rows]
        return rows, len(found) - len(kept)

    async def prompt(self, who: Who, type_id: str, version: int) -> Json | None:
        """What the first reader is asked for a document read with the version, with a marker where its pages go. A
        correction it is given that was made on a read of a file `who` may not read is left out and counted, as in
        `list_examples`; a person in a team that masks personal data reads each one hidden. The rows are read in one
        transaction, closed before Files is asked."""
        async with isolation.request_transaction():
            try:
                t = await self.resolve(who, type_id, version)
            except DocumentTypeMissingError:
                return None
            fields = [FIELD(f) for f in t["fields"]]
            given = await self.examples(who.tenant_id, who.team, type_id, [f["key"] for f in fields], fields)
            files = await self.extractor.store.files_of(who.team, [str(e["extractionId"]) for e in given])
        hidden = await self.files.unreadable(who, files.values())
        kept = [e for e in given if files.get(str(e["extractionId"])) not in (None, *hidden)]
        if await self.extractor.sees_masked(who):
            kept = [masking.seen("DocumentTypeExample", e, masking.NO_FIELDS) for e in kept]
        asked = first_ask(fields, {1: DOCUMENT_HERE}, many=t["many"], examples=kept, instructions=t["instructions"])
        return {
            "typeId": type_id,
            "version": version,
            "system": asked.system,
            "user": asked.user,
            "answerSchema": asked.schema,
            "examples": len(kept),
            "hiddenExamples": len(given) - len(kept),
        }

    async def remove_example(self, who: Who, type_id: str, example_id: str) -> bool:
        self._may_write(who)
        if await self._own(who, type_id) is None:
            return False
        return await self.store.remove_example(who.team, type_id, example_id)

    # ── tests ──

    async def estimate(self, who: Who, type_id: str, version: int) -> Json | None:
        """What testing the version spends before it is run: a read per sample, at most MAX_TEST_SAMPLES samples."""
        # Every row it reads in one transaction, closed before the policies and the price are asked for.
        async with isolation.request_transaction():
            if await self._own(who, type_id) is None or (v := await self.store.version(type_id, version)) is None:
                return None
            samples = min(len(await self.store.samples(type_id)), MAX_TEST_SAMPLES)
            measured = await self._measured(type_id)
        cost = await self._cost(who, samples, measured, many=v.many, tier=tier_of(v.page_images))
        return {**cost, "samples": samples, "capped": MAX_TEST_SAMPLES}

    async def spend(self, who: Who, type_id: str, files: int, *, many: bool, tier: str | None) -> Json | None:
        """What reading `files` files with a version of the type spends, by the estimate a test is given. None for a
        type the team does not have."""
        async with isolation.request_transaction():
            if await self._own(who, type_id) is None:
                return None
            measured = await self._measured(type_id)
        return await self._cost(who, files, measured, many=many, tier=tier)

    async def _measured(self, type_id: str) -> Measured:
        """What the type's own reads spent, then the tenant's. A reasoning model's output dwarfs a fixed guess (2,300
        tokens a call against 600 on the baseline), so what reading measured is priced before the guess."""
        store = self.extractor.store
        return [("type", await store.tokens_per_read(type_id)), ("tenant", await store.tokens_per_read(None))]

    async def _cost(self, who: Who, files: int, measured: Measured, *, many: bool, tier: str | None) -> Json:
        """The calls and dollars of reading `files` files, from a read whose readers agree to the most a read makes.
        A guess is per call, and only of the calls whose number is known: the pages Accurate reads one by one are
        not, so a type and a tenant with no accurate read have no accurate price."""
        used = await self.extractor.used_tier(who, tier)
        least, most = self.extractor.calls_of_a_read(many=many)
        tokens, basis = next(((by[used], basis) for basis, by in measured if used in by), (None, "default"))
        if tokens is None and used == FAST:
            tokens = (float(TOKENS_IN_PER_CALL * least), float(TOKENS_OUT_PER_CALL * least))
        out: Json = {
            "calls": files * least, "maxCalls": files * most, "alias": ALIAS, "estimatedCost": None, "basis": basis,
            "readingTier": used,
        }  # fmt: skip
        price = await self.prices.price(ALIAS, tenant=who.tenant_id) if self.prices is not None and tokens else None
        if price is not None and tokens is not None:
            a_read = (price[0] * Decimal(str(tokens[0])) + price[1] * Decimal(str(tokens[1]))) / Decimal(1_000_000)
            out["estimatedCost"] = str((a_read * files).quantize(Decimal("0.0001")))
            out["maxCost"] = str((a_read * files * most / least).quantize(Decimal("0.0001")))
        return out

    async def start_test(self, who: Who, type_id: str, version: int) -> Json | None:
        self._may_write(who)
        # The run's row commits before the task that runs it starts, so the task finds it.
        async with isolation.request_transaction():
            if await self._own(who, type_id) is None or await self.store.version(type_id, version) is None:
                return None
            samples = await self.store.samples(type_id)
            if not samples:
                raise InvalidRequestError("add a sample before testing a version")
            test = TestRow(
                tenant_id=who.tenant_id,
                id=f"dtt_{uuid.uuid4().hex[:12]}",
                type_id=type_id,
                version=version,
                team=who.team,
                status="queued",
                samples=min(len(samples), MAX_TEST_SAMPLES),
                result=None,
                error=None,
                asked_by=who.actor,
                asked_at=self.clock(),
                finished_at=None,
            )
            await self.store.insert_test(test)
        await self._later(test)
        return _test_view(test)

    async def get_test(self, who: Who, type_id: str, test_id: str, *, masked: bool = False) -> Json | None:
        """The test run as `who` sees it: each sample's result from a file they may not read (its name and the values
        read from it) left out whole and counted in hiddenSamples. A sample's file is the sample's own, or, for a
        sample removed since the run, its extraction's; one whose file is unknown is hidden. The rows are read in one
        transaction, closed before Files is asked. The run's figures (`result.fields`, `result.accuracy`) are scored
        over the samples left in, so they never say how a hidden sample read. A failed run holds a code and its fixed
        words, no text from a file or a reply, so they are shown to everyone who may see the run. `masked` is
        `sees_masked(who)`, asked by the route before this reads its first row: the expected and read values are then
        masked, each field judged by its key or its label in any version of the type."""
        hidden = masking.NO_FIELDS
        async with isolation.request_transaction():
            if await self._own(who, type_id) is None:
                return None
            found = await self.store.test(test_id)
            if found is None or found.type_id != type_id:
                return None
            listed = (found.result or {}).get("samples") or []
            results = [an_object(r, "a sample's result") for r in a_list(listed, "a test's samples")]
            if not results:
                return _test_view(found)
            if masked:
                # A sample belongs to no version: its values are judged by every version's fields.
                hidden = protected_by({"versions": [_version_view(v) for v in await self.store.versions(type_id)]})
            of_sample = {s.id: s.file_id for s in await self.store.samples(type_id)}
            gone = [r.get("extractionId") for r in results if r.get("sampleId") not in of_sample]
            of_read = await self.extractor.store.files_of(who.team, [str(g) for g in gone if g])
        file_of = [of_sample.get(str(r.get("sampleId"))) or of_read.get(str(r.get("extractionId"))) for r in results]
        out = _test_view(found)
        unreadable = await self.files.unreadable(who, (f for f in file_of if f is not None))
        rows = [r for r, f in zip(results, file_of, strict=True) if f is not None and f not in unreadable]
        stored = an_object(out["result"], "a test's result")
        per, accuracy = figures(an_object(stored.get("fields") or {}, "a test's fields"), rows)
        kept: list[JsonValue] = [*rows]
        out["result"] = {**stored, "samples": kept, "fields": cast(JsonValue, per), "accuracy": accuracy}
        out["hiddenSamples"] = len(results) - len(rows)
        return masking.seen("TestRun", out, hidden) if masked else out

    async def resume(self) -> int:
        pending = await self.store.pending_tests()
        for t in pending:
            await self._later(t)
        return len(pending)

    async def drain(self) -> None:
        """Waits until no test run is running in this process (tests and shutdown)."""
        await self._pending.none()

    async def _later(self, test: TestRow) -> None:
        self._pending.add()
        await background.start(self._as_owner(test), key=READING_PROCESS)

    async def _as_owner(self, test: TestRow) -> None:
        """The run as the test's own tenant and team: a restart picks tests up with no request behind them. It runs on
        the supervisor, which shows a failure on /health/background."""
        try:
            with isolation.scope(test.tenant_id, test.team):
                await self._run(test)
        finally:
            self._pending.done()

    async def _run(self, test: TestRow) -> None:
        test_id = test.id
        who = Who(tenant_id=test.tenant_id, team=test.team, actor=test.asked_by)
        try:
            await self.store.set_test(test_id, {"status": "running"})
            version = await self.resolve(who, test.type_id, test.version)
            fields = [FIELD(f) for f in version["fields"]]
            samples = (await self.store.samples(test.type_id))[:MAX_TEST_SAMPLES]
            rows: list[SampleCompared] = []
            for s in samples:
                # Keyed by test and sample, so a test resumed after a restart reads the extractions it already made.
                _, answer = await self.extractor.ask(
                    who,
                    s.file_id,
                    {"documentTypeId": test.type_id, "version": test.version},
                    idempotency_key=f"{test_id}:{s.id}",
                    inline=True,
                )
                rows.append(self._compare(fields, version["many"], s, answer))
            await self.store.set_test(
                test_id, {"status": "done", "result": self._summary(fields, rows), "finished_at": self.clock()}
            )
        except Exception as e:
            # The log keeps the error's type and the row its code (TEST_FAILURES): the error's own text can repeat the
            # file, so it is kept nowhere.
            log.warning(
                "document type test failed", extra={"test": test_id, "code": TEST_FAILED, "error": type(e).__name__}
            )
            await self.store.set_test(test_id, {"status": "failed", "error": TEST_FAILED, "finished_at": self.clock()})

    @staticmethod
    def _compare(fields: list[FieldDefinition], many: bool, sample: SampleRow, answer: Json) -> SampleCompared:
        # `expected` is the sample's stored JSON, read as it was written: a list of records for a type that reads
        # many, else one record. The answer's records and fields are read as objects and lists, so an answer of
        # another shape fails the test run.
        expected = sample.expected
        out: SampleCompared = {
            "sampleId": sample.id,
            "name": sample.name,
            "extractionId": answer.get("id"),
            "status": answer.get("status"),
        }
        # Whether a layout template read the sample, so a version's templates are seen to match before it is used.
        if answer.get("path"):
            out["path"] = answer["path"]
        if answer.get("templateId"):
            out["templateId"] = answer["templateId"]
        if answer.get("status") != "done":
            out["fields"] = {}
            return out
        wanted: list[Any] = expected if many else [expected]
        records: JsonValue = (answer.get("records") or []) if many else [answer]
        compared: dict[str, list[FieldCompared]] = {}
        for i, want in enumerate(wanted):
            got_records = a_list(records, "an extraction's records")
            got = an_object(got_records[i], "an extraction's record")["fields"] if i < len(got_records) else {}
            for f in fields:
                key = f["key"]
                if key not in want:
                    continue
                read = an_object(got, "a record's fields").get(key) or {}
                value = an_object(read, f"the field {key}").get("value")
                compared.setdefault(key, []).append(
                    {"expected": want[key], "got": value, "match": matches(f, want[key], value)}
                )
        out["fields"] = compared
        return out

    @staticmethod
    def _summary(fields: list[FieldDefinition], rows: list[SampleCompared]) -> TestResult:
        per, accuracy = figures([f["key"] for f in fields], rows)
        return {"samples": rows, "fields": per, "accuracy": accuracy}


def figures(keys: Iterable[str], rows: Iterable[object]) -> tuple[dict[str, FieldScore], float | None]:
    """Each field's matches, misses and accuracy over the compared `rows` (a `SampleCompared`, or the same read back
    from a stored result), and the accuracy over all of them. The one place the figures are made: a run's result is
    scored over every sample, and a person's view of it over the rows they may read (`get_test`)."""
    compared = [json_object(json_object(r).get("fields")) for r in rows]
    per: dict[str, FieldScore] = {}
    for key in keys:
        seen = [json_object(c) for fields in compared for c in json_list(fields.get(key))]
        hit = sum(1 for c in seen if c.get("match"))
        per[key] = {
            "matches": hit,
            "misses": len(seen) - hit,
            "accuracy": round(hit / len(seen), 4) if seen else None,
        }
    total = sum(p["matches"] + p["misses"] for p in per.values())
    hits = sum(p["matches"] for p in per.values())
    return per, round(hits / total, 4) if total else None


# A template is offered once this many checked reads share one layout, unless the type's
# version sets its own (`offerAt`).
DEFAULT_OFFER_AT = 5
# How many of a type's examples a read is given: the newest per field it asks, and at most this many in all.
EXAMPLES_PER_FIELD = 3
EXAMPLES_IN_ALL = 12
MIN_OFFER_AT = 2
# How many of a type's latest reads an offer looks through.
TEMPLATE_OFFER_READS = 200
MAX_SUGGEST_READS = 20


def default_document_types(files: Files, engine: Any, settings: Settings, extractor: Extractor) -> DocumentTypes:
    """On the extractor this app serves, which then resolves `documentTypeId` through them; prices from
    models-service when it is configured, else the estimate gives calls without a cost."""
    prices: Prices | None = None
    if settings.models is not None:
        try:
            prices = ModelsPrices(
                ServiceClient.for_settings(settings, service="documents", audience="models", scopes=["settings:view"])
            )
        except ValueError as e:  # no service signing key outside dev
            log.warning("no service signing key; test estimates carry no cost", extra={"error": str(e)})
    types = DocumentTypes(DocumentTypesStore(engine), files, extractor, prices)
    extractor.types = types
    return types
