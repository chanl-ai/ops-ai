# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Extraction (moved to documents-service): a clean file and a schema in, every field back with its
value, confidence, page, quote and whether a person must check it. The workflow step, agents and outside callers all
ask here, so they get one answer.

The file is parsed into pages (ops_ingest), the model is asked once through models-service (and once more with the
schema errors), and each field is scored by ops_extract's checks against the field's, the schema's and the workspace
floor: the model never sets a confidence. A file of up to `SYNC_PAGES` pages and `SYNC_BYTES` bytes is answered at
once; a larger one is queued, runs as a task in this process with its status on its row, and is picked up again when
documents-service restarts (`resume`), so a restart never loses one."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, NamedTuple, Protocol, TypedDict, cast

import httpx
import regex

from ops_access import team_off, team_on
from ops_contracts import readings as readings_contract
from ops_contracts.field_values import FIELD_TYPES, required_empty
from ops_documents import markdown, second_read
from ops_documents.errors import (
    IdempotencyConflictError,
    InvalidRequestError,
    PageOutOfRangeError,
    PolicyUnreadError,
    RequiredFieldsEmptyError,
    StateError,
)
from ops_documents.files import Files, Who
from ops_documents.job_runner import Busy, JobRunner, busy, worker_name
from ops_documents.masking import (
    envelope,
    protected,
    seen,
)
from ops_documents.models import reading_words
from ops_documents.pending import Pending
from ops_documents.readings import (
    MARKDOWN_PAGES,
    PAST_LIMIT,
    SYNC_BYTES,
    SYNC_PAGES,
    WORKER_LOST,
    Readings,
    ocr_of,
)
from ops_documents.store import ExtractionRow, ExtractionsStore
from ops_documents.store.document_types import SINGLE
from ops_documents.store.extractions import CorrectedEvent, NewExample, RevisionChangedError, file_read
from ops_documents.store.jobs import EXTRACTION, Held, holding, jobs_for
from ops_extract import boxes, classify, forms_map, page_images, prompt, result, rules, shapes, templates
from ops_extract.checks import CLEAN_RULES, DEFAULT_FLOOR, Place, in_quote, threshold
from ops_extract.floor import FloorUnreadError, PlatformFloor
from ops_extract.layout import layout_of, page_text
from ops_extract.pages import Pages
from ops_extract.shapes import Box, Check, DocumentKind, FieldDefinition, Layout, SavedTemplate
from ops_files_client import FileInfo
from ops_identity import ServiceCallError, ServiceClient, ServiceUnreachable
from ops_ingest.reading import Reading, ReadingError, read
from ops_ingest.reading.models import NO_WORDS
from ops_pii import PLACEHOLDERS, holds_placeholder, mask
from ops_service_kit import narrow
from ops_service_kit.http import Json, JsonList, JsonValue
from ops_service_kit.listing import ListParams
from ops_service_kit.logging import get_logger
from ops_service_kit.model_calls import CUT_OFF, DECLINED, EMPTY, ENDINGS, FILTERED, ModelCallError, ModelCalls
from ops_service_kit.model_calls import Usage as CallUsage
from ops_service_kit.narrow import Malformed, a_list, an_object, entries, json_object, required
from ops_service_kit.settings import Settings
from ops_store import isolation
from ops_store.documents import stored
from ops_store.jobs import DONE, FAILED, Job, LeaseLost
from ops_store.listing import ListPage
from ops_store.retry import try_again

log = get_logger("ops_documents.extraction")

ALIAS = "extract"
# The alias each step asks; a step not named asks the read's own alias. models-service answers an unbound alias from
# `default` (ops_service_kit.model_calls), so an install that binds only `extract` and `default` still reads.
VISION_ALIAS = markdown.ALIAS
JUDGE_ALIAS = "extract-judge"
STEP_ALIASES = {markdown.STEP: VISION_ALIAS, second_read.SECOND: VISION_ALIAS, second_read.JUDGE: JUDGE_ALIAS}
# Steps whose answer means nothing without the image: refused images fail the call instead of asking with text alone.
IMAGE_ONLY = {markdown.STEP}


# models-service's refusals a person can act on, as the read's error: a spent budget waits for its reset, a busy model
# for a minute. Anything else reads as the model being out of reach.
SPENT = "The team's model budget is spent; reads that call a model wait until it resets."
LATE = "The model did not answer in time. Try again, read fewer fields, or lower OPS_EXTRACT_OUTPUT_TOKENS."
REFUSALS = {
    "key_budget_exhausted": ("budget_exhausted", SPENT),
    "tenant_budget_exhausted": ("budget_exhausted", SPENT),
    "rate_limited": ("model_rate_limited", "The model is busy; try again in a minute."),
    "models_answer_unreadable": ("model_answer_unreadable", "The model's answer could not be read; try again."),
    # A reply billed but holding no answer: the read fails with why, and no field is saved from it.
    "reply_cut_off": (
        "reply_cut_off",
        "The model's reply was cut off at its length limit. Read fewer fields, or raise OPS_EXTRACT_OUTPUT_TOKENS.",
    ),
    "reply_declined": (
        "reply_declined",
        "The model declined to read this file. Read it on another model alias, or have a person read it.",
    ),
    "reply_filtered": (
        "reply_filtered",
        "The provider's content filter stopped the model's reply. Read it on another model alias, or have a person "
        "read it.",
    ),
    "reply_empty": ("reply_empty", "The model's reply held no answer. Try again, or read fewer fields."),
    # An alias the account has not set up (neither `extract` nor `default`): asking again cannot change that, so it is
    # not told as the model being out of reach.
    "alias_not_found": (
        "alias_not_found",
        "The model alias this read asks for is not set up, and neither is the default alias. An admin chooses the chat "
        "model on Settings > Workspace > Models.",
    ),
    "unknown_model_alias": (
        "unknown_model_alias",
        "The model alias this read asks for is not one models-service knows. An admin checks the alias on Settings > "
        "Workspace > Models.",
    ),
    # The connection's key, refused or never saved: an admin fixes it, so the read does not say to try again.
    "provider_auth_failed": (
        "provider_auth_failed",
        "The model provider refused the connection's key. An admin checks it on Settings > Model providers.",
    ),
    "provider_key_missing": (
        "provider_key_missing",
        "The model connection has no saved key. An admin adds it on Settings > Model providers.",
    ),
    # The provider has no such model, or the key cannot use it: the same call meets it again, so an admin picks another.
    "model_not_found": (
        "model_not_found",
        "The model provider does not have the model this read uses. An admin picks one it has on Settings > Model "
        "providers.",
    ),
    "models_timeout": ("model_late", LATE),
    "provider_timeout": ("model_late", LATE),
}
# Stored for a read that failed on something other than the file: the exception's text can hold a host, a path or a
# library's wording, so it goes to the log.
FAILED_WORDS = "The read did not finish. Try it again."
READS = ("fields", "propose")
PROPOSE_PAGES = 5


@dataclass
class Usage(CallUsage):
    """The model's calls and tokens over an extraction (the first ask and any re-ask), as models-service bills them,
    with what extraction keeps about page images."""

    # Every call that carried a page image: {step, pages, images, alias}, kept on the read.
    image_calls: JsonList = field(default_factory=JsonList)
    # Why an image was not sent though the read allowed it: the alias is not cleared for images.
    image_refused: str | None = None


class Models(Protocol):
    async def structured(
        self,
        system: str,
        user: str,
        schema: Json,
        *,
        run: str,
        step: str,
        tenant: str,
        usage: Usage | None = None,
        images: Sequence[page_images.PageImage] = (),
    ) -> JsonValue: ...


class Floors(Protocol):
    async def floor(self, tenant: str, team: str) -> float: ...


class PageImagePolicy(Protocol):
    async def allowed(self, tenant: str, team: str) -> bool:
        """Whether the team's pageImages policy lets its reads show the model page images."""
        ...


class ReadingTierPolicy(Protocol):
    async def tier(self, tenant: str, team: str) -> str | None:
        """The team's readingTier policy (fast or accurate), or None where the team and the account set none."""
        ...


FAST, ACCURATE = "fast", "accurate"
TIERS = (FAST, ACCURATE)
IMAGES_OFF = "Page images are not allowed in this team, so the pages were read from their text layer and OCR."
# A call that names accurate itself is refused rather than read fast: it asked for page images the team does not allow.
IMAGES_UNREAD = "The team's page images policy could not be read, so an accurate read cannot start. Try again shortly."
IMAGES_REFUSED = "Page images are not allowed in this team, so an accurate read cannot run. Ask for fast instead."


# How a read was made: from a layout template's zones or by the model.
PATH_TEMPLATE = "template"
PATH_MODEL = "model"
# Every field filled from the values typed into a fillable form: no model was asked.
PATH_FORM = "form"

# Reported when a person corrects a field (documents-service owns extraction.* events).
CORRECTED_EVENT = "extraction.corrected"


class ResolvedVersion(TypedDict):
    """A team's document type version as an extraction reads with it (`DocumentTypes.resolve`)."""

    id: str
    name: str
    version: int
    fields: list[Json]
    many: bool
    reviewBelow: float | None
    # Each date field holds it too (`document_types.dated`); a new version that names none keeps this one.
    dateOrder: str
    # The templates extraction tries: every one but those flagged for a rebuild.
    templates: list[Json]
    allTemplates: list[Json]
    checks: list[Json]
    pageImages: bool
    # The version's tier, or None to read the team's; what every reader of the type is told.
    readingTier: str | None
    instructions: str | None
    offerAt: int


class TypeResolver(Protocol):
    async def resolve(self, who: Who, type_id: str, version: int | None) -> ResolvedVersion:
        """{id, name, version, fields, many, reviewBelow} of a team's document type version."""
        ...

    async def list(self, who: Who) -> Sequence[DocumentKind]:
        """The team's document types: {id, name, description, latestVersion}, which classification reads."""
        ...

    async def name(self, who: Who, type_id: str) -> str | None:
        """One of the team's document types' name, or None when the team has no such type."""
        ...

    async def examples(
        self, tenant: str, team: str, type_id: str, keys: list[str], version: list[FieldDefinition]
    ) -> list[Json]:
        """The type's recent examples for the fields a read asks: field, printed line and value."""
        ...


@dataclass
class ModelsService:
    """Extraction's model calls on the one client (`ops_service_kit.model_calls`), with documents-service's own model
    key (`purpose:extract`, with its own budget), so this service holds no provider key. `extract` falls back to
    `default` while models-service has no such alias. What is extraction's own is what it does with a page image: an
    alias not cleared for images reads on with the text alone and says why, and every call that carried one is kept."""

    http: httpx.AsyncClient
    key: str
    alias: str = ALIAS
    # The most tokens the model may write in one reply; the default is Settings.extract_output_tokens's.
    output_tokens: int = Settings.model_fields["extract_output_tokens"].default

    async def structured(
        self,
        system: str,
        user: str,
        schema: Json,
        *,
        run: str,
        step: str,
        tenant: str,
        usage: Usage | None = None,
        images: Sequence[page_images.PageImage] = (),
        max_tokens: int | None = None,
    ) -> JsonValue:
        """`max_tokens` replaces the read's usual limit for this one call: the ask after a cut-off reply, which needs
        more room than the one that ran out."""
        spent = usage if usage is not None else Usage()

        def ask(alias: str) -> partial[Any]:
            # The tenant spends from its own share of this key, so one tenant cannot drain the others.
            calls = ModelCalls(self.http, self.key, alias)
            return partial(calls.structured, system, user, schema, tenant=tenant, step=step,
                           run=run, usage=spent, max_tokens=max_tokens or self.output_tokens)  # fmt: skip

        alias = STEP_ALIASES.get(step, self.alias)
        try:
            answer = await ask(alias)(parts=[i.part() for i in images])
        except ModelCallError as e:
            if not images or e.code != "images_not_cleared":
                raise
            refused = e.alias or alias
            spent.image_refused = f"The model alias {refused} is not cleared for page images."
            if step in IMAGE_ONLY:
                raise
            # Asked again on the alias that refused, so an unbound alias is not looked up a second time.
            return cast(JsonValue, await ask(refused)())
        if images:
            pages: JsonList = [*sorted({i.page for i in images})]
            spent.image_calls.append({"step": step, "pages": pages, "images": len(images), "alias": spent.alias})
        return cast(JsonValue, answer)


@dataclass
class PlatformFloors:
    """The workspace floor (platform-service's extractionFloor policy), read per extraction with this service's token
    for the extraction's tenant and team; an unreadable floor raises FloorUnreadError (ops_extract.floor)."""

    client: Callable[[str, str], ServiceClient]

    async def floor(self, tenant: str, team: str) -> float:
        return await PlatformFloor(self.client(tenant, team)).extraction_floor()


PAGE_IMAGES_POLICY = "pageImages"
READING_TIER_POLICY = "readingTier"
# The team's switch for personal data in what people see from AI, which covers document examples too.
MASKING_POLICY = "aiStepsMaskPersonalData"


class MaskingPolicy(Protocol):
    async def masks(self, tenant: str, team: str) -> bool:
        """Whether people in the team see personal data masked; masked unless the team turned it off."""
        ...


@dataclass
class PlatformMasking:
    """The team's aiStepsMaskPersonalData policy, read live: masked unless the team set false, and masked when the
    policy cannot be read, so a failed read never shows a number in full."""

    client: Callable[[str, str], ServiceClient]

    async def masks(self, tenant: str, team: str) -> bool:
        try:
            found = await self.client(tenant, team).get(f"/v1/policies/{MASKING_POLICY}")
        except (ServiceCallError, ServiceUnreachable):
            return True
        return not team_off(an_object(found or {}, f"the {MASKING_POLICY} policy").get("value"), team)


@dataclass
class PlatformPageImages:
    """The team's pageImages policy, read live from platform-service on each read that could send an image. For an
    extraction a policy that cannot be read counts as off (`allowed`): a failed read must never send a page. A
    reading tells the two apart (`read`), so a failed read does not make a second reading without pictures."""

    client: Callable[[str, str], ServiceClient]

    async def allowed(self, tenant: str, team: str) -> bool:
        return await self.read(tenant, team) is True

    async def read(self, tenant: str, team: str) -> bool | None:
        try:
            found = await self.client(tenant, team).get(f"/v1/policies/{PAGE_IMAGES_POLICY}")
        except (ServiceCallError, ServiceUnreachable) as e:
            log.warning("pageImages policy unread; no page image is sent", extra={"tenant": tenant, "error": str(e)})
            return None
        return team_on(an_object(found or {}, f"the {PAGE_IMAGES_POLICY} policy").get("value"), team)

    async def tier(self, tenant: str, team: str) -> str | None:
        """The team's readingTier, else the account's (`*`); None when neither is set, so the read falls to what
        pageImages allows. A policy that cannot be read is fast: a team that chose fast is never billed for vision
        reads while platform-service is out of reach."""
        try:
            found = await self.client(tenant, team).get(f"/v1/policies/{READING_TIER_POLICY}")
        except (ServiceCallError, ServiceUnreachable) as e:
            log.warning("readingTier policy unread; reading fast", extra={"tenant": tenant, "error": str(e)})
            return FAST
        held = json_object(an_object(found or {}, f"the {READING_TIER_POLICY} policy").get("value"))
        part = held.get(team) if team in held else held.get("*")
        return str(part) if part in TIERS else None


RETRIES_POLICY = "extractRetries"
AFTER_RETRY_POLICY = "extractAfterRetry"
REQUIRED_POLICY = "confirmNeedsRequired"
# What applies while a team has chosen nothing, and when platform-service cannot answer: a policy outage must neither
# fail a read nor ask the model more often than the default.
DEFAULT_RETRIES, DEFAULT_AFTER, DEFAULT_REQUIRED = 1, "review", "unfinished"
RETRIES = ("0", "1", "2")
AFTER_RETRY = ("review", "fail")
REQUIRED_MODES = ("unfinished", "every")


class RetryPolicy(Protocol):
    async def rule(self, tenant: str, team: str) -> tuple[int, str]:
        """How many more asks a read makes after a reply ended early, and what follows when they are spent: `review`
        (a person types the required fields) or `fail` (the read fails with the first ending's code)."""
        ...


class RequiredPolicy(Protocol):
    async def mode(self, tenant: str, team: str) -> str:
        """Which reads Confirm holds until every required field has a value: `unfinished` (a read no reply answered)
        or `every`."""
        ...


async def _team_choice(client: Callable[[str, str], ServiceClient], tenant: str, team: str, key: str) -> str | None:
    """The team's choice in a per-team choice policy, else the account's (`*`); None when neither is set or the
    policy cannot be read."""
    try:
        found = await client(tenant, team).get(f"/v1/policies/{key}")
    except (ServiceCallError, ServiceUnreachable) as e:
        log.warning("policy unread; its default applies", extra={"tenant": tenant, "policy": key, "error": str(e)})
        return None
    held = json_object(an_object(found or {}, f"the {key} policy").get("value"))
    part = held.get(team) if team in held else held.get("*")
    return None if part is None else str(part)


@dataclass
class PlatformRetryRule:
    """The team's extractRetries and extractAfterRetry, read live when a reply first ends early, so a read whose
    replies all answer never asks platform-service."""

    client: Callable[[str, str], ServiceClient]

    async def rule(self, tenant: str, team: str) -> tuple[int, str]:
        retries = await _team_choice(self.client, tenant, team, RETRIES_POLICY)
        after = await _team_choice(self.client, tenant, team, AFTER_RETRY_POLICY)
        return (
            int(retries) if retries in RETRIES else DEFAULT_RETRIES,
            after if after in AFTER_RETRY else DEFAULT_AFTER,
        )


@dataclass
class PlatformRequiredMode:
    """The team's confirmNeedsRequired, read live at each Confirm."""

    client: Callable[[str, str], ServiceClient]

    async def mode(self, tenant: str, team: str) -> str:
        held = await _team_choice(self.client, tenant, team, REQUIRED_POLICY)
        return held if held in REQUIRED_MODES else DEFAULT_REQUIRED


@dataclass
class Pictures:
    """A read's page images, drawn only when one is about to be sent and only after the team's policy allows it, so a
    read with nothing in doubt never fetches the file again or asks platform-service."""

    load: Callable[[], Awaitable[bytes]]
    mime: str
    allow: Callable[[], Awaitable[bool]]
    # Each page's clockwise turn to upright, as its reading recorded it; a page not listed is checked once when drawn.
    turns: dict[int, int] = field(default_factory=dict[int, int])
    # How long Tesseract's orientation check may take on one page (OPS_DOCUMENTS_UPRIGHT_TIMEOUT_S).
    upright_timeout_s: float = Settings.model_fields["documents_upright_timeout_s"].default
    _allowed: bool | None = None
    _data: bytes | None = None
    _drawn: dict[int, Any] = field(default_factory=dict[int, Any])
    # PDFium is not thread-safe: pages read at once (the vision transcription) are drawn one at a time.
    _drawing: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def allowed(self) -> bool:
        if self._allowed is None:
            self._allowed = await self.allow()
        return self._allowed

    async def _page(self, n: int) -> Any:
        async with self._drawing:
            if n not in self._drawn:
                if self._data is None:
                    self._data = await self.load()
                self._drawn |= await asyncio.to_thread(page_images.render, self._data, self.mime, [n])
        return self._drawn.get(n)

    async def whole(self, pages: Sequence[int]) -> list[page_images.PageImage]:
        """Whole pages, at most MAX_PAGES of them, or none when the policy says no."""
        if not pages or not await self.allowed():
            return []
        out: list[page_images.PageImage] = []
        for n in list(pages)[: page_images.MAX_PAGES]:
            if (image := await self._page(n)) is not None:
                out.append(page_images.whole(n, page_images.turned(image, await self._turn(n, image))))
        return out

    async def upright(self, n: int) -> page_images.PageImage | None:
        """Page `n` whole and turned the right way up, for the vision model; None when the policy says no."""
        if not await self.allowed():
            return None
        image = await self._page(n)
        if image is None:
            return None
        return page_images.whole(n, page_images.turned(image, await self._turn(n, image)))

    async def _turn(self, n: int, image: Any) -> int:
        """Page `n`'s turn to upright: the reading's, else one orientation check kept for the rest of the read, so the
        vision reader, the second reader, the judge and every crop see the page the same way up."""
        if n not in self.turns:
            self.turns[n] = await asyncio.to_thread(page_images.turn_of, image, timeout_s=self.upright_timeout_s)
        return self.turns[n]

    async def crops(self, boxed: dict[str, list[Box]]) -> dict[str, page_images.PageImage]:
        """Per field, the part of its page around its boxes, or none when the policy says no."""
        if not boxed or not await self.allowed():
            return {}
        out: dict[str, page_images.PageImage] = {}
        for key, found in boxed.items():
            page = found[0]["page"]
            if (image := await self._page(page)) is not None:
                turn = await self._turn(page, image)
                out[key] = page_images.crop(page, image, [b for b in found if b["page"] == page], turn)
        return out


# Why a field read below its threshold is read again with its crop, as a re-read is told.
LOW_CONFIDENCE = "was read with too little confidence to trust"


class CheckRejected(Exception):
    """A check whose `onFail` is reject failed: the extraction ends failed, naming it."""

    def __init__(self, check: str) -> None:
        super().__init__(f"The read failed the check {check}, which rejects the document.")
        self.check = check


# Settled answers a retry with the same key reads instead of running again: the same read gives the same failure, and a
# file cannot grow the page a read named.
FINAL_ERRORS = ("schema_error", "check_rejected", "page_out_of_range", *sorted(ENDINGS))
# A background read is run at most this often under one Idempotency-Key; asked again after that, its failure stands.
MAX_TRIES = 5
TOO_MANY_TRIES_CODE = "too_many_tries"
TOO_MANY_TRIES = f"stopped after {MAX_TRIES} tries"


def reply_logged(code: str | None, *said: object) -> Json:
    """What a log line keeps of a model's reply: its code and how long it was. Never a word of it, since a reply, a
    refusal and what a schema says of a reply can each repeat the file."""
    return {"code": code, "length": sum(len(str(words)) for words in said if words)}


class UnfitReply(Exception):
    """A model's reply that still does not fit its schema after the one re-ask."""

    def __init__(self, errors: list[str], said: str) -> None:
        super().__init__(said)
        self.errors: JsonList = [*errors]
        self.said = said


# The step of each ask of the first reader: the first, the one re-ask of a reply that did not fit, and the asks after a
# reply that ended early (`extract:retry`, then `extract:retry:2`), so models-service logs and bills each try apart.
REASK_STEP = "extract:reask"
RETRY_STEP = "extract:retry"
# A reply that ran out of room or held nothing is worth asking again; a declined or filtered one gets the same refusal.
RETRYABLE = (CUT_OFF, EMPTY)
INCOMPLETE = "incomplete_reply"


class NoAnswer(Exception):
    """Every ask of a read ended without an answer. `first` ended the first ask that did, `last` the last ask (an
    ending, or the outage or refusal that followed one), `tries` is how many asks were made and `after` the team's
    extractAfterRetry choice."""

    def __init__(self, first: ModelCallError, last: ModelCallError, tries: int, after: str) -> None:
        super().__init__(str(last))
        self.first, self.last, self.tries, self.after = first, last, tries, after


def fingerprint_of(out: Json, layout: Layout) -> str:
    """A single-record read's layout without its values, from the boxes its fields were found in."""
    fields = an_object(out.get("fields") or {}, "fields")
    found = {k: boxes.boxes_of(an_object(f, f"field {k}").get("boxes")) for k, f in fields.items()}
    return templates.fingerprint(templates.Read(layout, found))


def _recorded(out: Json, usage: Usage) -> None:
    """Every call that carried a page image, and why one was not sent, on the read."""
    if usage.image_calls:
        out["imageCalls"] = usage.image_calls
    if usage.image_refused:
        out["imageRefused"] = usage.image_refused


def _whole(value: JsonValue, what: str) -> int:
    """A count (billed tokens, a page or token limit) as `int()` reads it: "2" and 2.0 count; None, a list or an
    object is not a number and fails the call."""
    if not isinstance(value, int | float | str):
        raise TypeError(f"{what} {value!r} is not a number")
    return int(value)


def _confidence(result: Json) -> float:
    """A field's stored confidence as `float()` reads it: missing or empty is 0.0, and "0.9" reads; a list or an
    object is not a number and fails the correction."""
    value = result.get("confidence") or 0.0
    if not isinstance(value, int | float | str):
        raise TypeError(f"confidence {value!r} is not a number")
    return float(value)


# One change a correction makes: the path, the action, the original, the corrected value, the original's confidence
# and, for a set, the leaf as it was (what the type's example is taught from).
Change = tuple[str, str, JsonValue, JsonValue, float, Json | None]


def _results(fields: Json, path: str) -> Json:
    """The one result a path names in a stored answer (a leaf, a cell, a group or a list); a path that names none, or
    several, is refused."""
    found = rules.results_at(fields, path)
    if len(found) != 1:
        raise InvalidRequestError(f"there is no field {path}")
    return found[0]


def _one_leaf(fields: Json, path: str) -> Json:
    found = _results(fields, path)
    if isinstance(found.get("rows"), list) or isinstance(found.get("fields"), dict):
        raise InvalidRequestError(f"{path} is a group or a list; correct a field or a cell under it")
    return found


def _a_list(fields: Json, path: str) -> Json:
    found = _results(fields, path)
    if not isinstance(found.get("rows"), list):
        raise InvalidRequestError(f"{path} is not a list")
    return found


def _definition(fields: list[FieldDefinition], path: str) -> FieldDefinition:
    """The field definition a path names, its row indexes read as any row."""
    asked = fields
    found: FieldDefinition | None = None
    for step in rules.shape_path(path).replace("[*]", "").split("."):
        found = next((f for f in asked if f["key"] == step), None)
        if found is None:
            raise InvalidRequestError(f"there is no field {path}")
        asked = shapes.children(found)
    assert found is not None
    return found


def _rechecked(answer: Json, request: Json) -> str:
    """A single read's checks and verdict worked out again after a person changed it, with no model call. A leaf a
    check held is let go first, back to the review its own confidence asks; the judge's and the readers' doubts stay
    unless a person settled the leaf. Returns the outcome."""
    fields = an_object(answer["fields"], "fields")
    defs = dict(shapes.leaves(fields_of(request)))
    below = review_below(request)
    kept = answer.get("floor")
    floor = float(kept) if isinstance(kept, int | float) and not isinstance(kept, bool) else DEFAULT_FLOOR
    judged: set[str] = set()
    unsettled: dict[str, str] = {}
    for path, r in result.walked(fields):
        settled = bool(r.get("corrected") or r.get("confirmed"))
        if str(r.get("rejected") or "").startswith(rules.CHECK_PREFIX):
            del r["rejected"]
            f = defs.get(rules.shape_path(path), {"key": path})
            conf = r.get("confidence")
            own = (
                bool(f.get("alwaysReview"))
                or (isinstance(conf, int | float) and conf < threshold(f, below, floor))
                or (r.get("value") is None and bool(f.get("required")))
            )
            r["needsReview"] = own and not settled
        if r.get("status") == result.JUDGED:
            judged.add(path)
        elif r.get("status") in (result.DISAGREED, result.ONE_READER) and not settled:
            unsettled[path] = str(r.get("reason") or "")
    rules.apply(fields, [CHECK(c) for c in entries(request.get("checks"))])
    return result.marked(answer, judged, unsettled)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _check_rules(field: Json) -> None:
    """A field's own rules are refused when saved, not when a value meets them: a pattern that does not
    compile, emptyWhen that is not a short list of phrases, or a cleanup rule that is not one of CLEAN_RULES."""
    pattern = field.get("pattern")
    if pattern is not None:
        if not isinstance(pattern, str) or not pattern or len(pattern) > 200:
            raise InvalidRequestError(
                f"field {field['key']}: pattern is a regular expression of at most 200 characters"
            )
        try:
            regex.compile(pattern)
        except regex.error as e:
            raise InvalidRequestError(f"field {field['key']}: pattern does not compile: {e}") from e
    phrases = field.get("emptyWhen")
    if phrases is not None and (
        not isinstance(phrases, list)
        or len(cast(list[Any], phrases)) > 20
        or not all(isinstance(p, str) and 0 < len(p) <= 200 for p in cast(list[Any], phrases))
    ):
        raise InvalidRequestError(f"field {field['key']}: emptyWhen is a list of up to 20 phrases")
    if "keyField" in field and not isinstance(field["keyField"], bool):
        raise InvalidRequestError(f"field {field['key']}: keyField is true or false")
    rules = field.get("clean")
    if rules is not None and (not isinstance(rules, list) or not all(r in CLEAN_RULES for r in cast(list[Any], rules))):
        raise InvalidRequestError(f"field {field['key']}: clean lists rules from {', '.join(CLEAN_RULES)}")


def _key_hash(who: Who, key: str) -> str:
    return sha(f"{who.tenant_id}\n{who.team}\n{who.actor}\n{key}")


# What a stored request holds, read as the shapes `request_of` and the version's checks let it be saved as.
FIELD = stored(FieldDefinition)
CHECK = stored(Check)
TEMPLATE = stored(SavedTemplate)


def fields_of(request: Json) -> list[FieldDefinition]:
    """The fields a stored request asks for; one that is not an object, or has no text key, fails the read."""
    return [FIELD(f) for f in entries(request.get("fields"))]


def review_below(request: Json) -> float | None:
    """The confidence below which a stored request's fields wait for a person; a value that is not one fails the read,
    as the scorer would."""
    return None if request.get("reviewBelow") is None else required(request, "reviewBelow", float)


class Asked(NamedTuple):
    """What the first reader of a document is asked: its system text, its question and the schema of its answer."""

    system: str
    user: str
    schema: Json


def first_ask(
    fields: list[FieldDefinition], texts: dict[int, str], *, many: bool, examples: list[Json], instructions: str | None
) -> Asked:
    """The first reader's ask over a document's pages. The one place it is put together: a read sends it, and a
    document type's prompt shows it."""
    return Asked(
        prompt.SYSTEM + markdown.READER_NOTE,
        prompt.user_prompt(fields, texts, many=many, examples=examples, instructions=instructions),
        prompt.schema_for(fields, many=many),
    )


def told(row: ExtractionRow) -> str | None:
    """The type version's instructions the request carries, for every reader and the judge."""
    note = row.request.get("instructions")
    return note if isinstance(note, str) else None


def request_of(body: Json, *, saved: bool = False) -> Json:
    """The extraction asked for, checked: fields with a key and a known type, and the options that change the answer.
    A full-text or proposed read names no fields. A `saved` type's version was checked when it was saved, under the
    rules of its day, so the field cap is not applied to it again."""
    read = body.get("read") or "fields"
    if read not in READS:
        raise InvalidRequestError(f"read is one of {', '.join(READS)}")
    fields = body.get("fields") if read == "fields" else []
    if not isinstance(fields, list) or (read == "fields" and not fields):
        raise InvalidRequestError("fields is a list of at least one field")
    # Every problem with the shape at once, each by its path, so a person fixes a nested type in one go.
    problems = shapes.shape_problems(fields, many=bool(body.get("many")), leaf_types=FIELD_TYPES, capped=not saved)
    if not problems:
        for path, leaf in shapes.leaves([FIELD(f) for f in fields]):
            try:
                _check_rules({**json_object(cast(JsonValue, leaf)), "key": path})
            except InvalidRequestError as e:
                problems.append(str(e))
    if problems:
        raise InvalidRequestError("; ".join(problems))
    below = body.get("reviewBelow")
    if below is not None and (isinstance(below, bool) or not isinstance(below, int | float) or not 0 <= below <= 1):
        raise InvalidRequestError("reviewBelow is a confidence between 0 and 1")
    request: Json = {
        "fields": fields,
        "many": bool(body.get("many")),
        "ocr": body.get("ocr") is not False,
        "reviewBelow": float(below) if below is not None else None,
    }
    if body.get("documentType"):
        request["documentType"] = body["documentType"]
    if body.get("classification"):
        request["classification"] = body["classification"]
    if body.get("templates"):
        # The type version's layout templates, tried before the model.
        request["templates"] = body["templates"]
    if body.get("checks"):
        # The type version's checks across fields, run after scoring.
        request["checks"] = body["checks"]
    if body.get("pageImages"):
        # The type version lets reads show the model page images, still under the team's policy and the alias.
        request["pageImages"] = True
    if body.get("readingTier") in TIERS:
        # The tier the call or the type version asks; absent, the request (and its hash) is as before.
        request["readingTier"] = body["readingTier"]
    if isinstance(note := body.get("instructions"), str) and note.strip():
        # The type version's words for every reader; absent, the request (and its hash) is as before.
        request["instructions"] = note
    if read != "fields":
        request["read"] = read
    for name in ("hint", "proposePages", "maxPages", "maxTokens"):
        if body.get(name) is not None:
            request[name] = body[name]
    if body.get("pages") is not None:
        # A split segment's pages: only these reach the model, applied before maxPages.
        request["pages"] = list[JsonValue](page_list(body["pages"]))
    return request


def version_body(t: ResolvedVersion, asked: Json | None = None) -> Json:
    """The body of a read with a document type's version: its fields and options, and what the call that names it
    (`asked`) sets for itself."""
    asked = asked or {}
    below, tier = asked.get("reviewBelow"), _called_tier(asked) or t.get("readingTier")
    return {
        "fields": [*t["fields"]],
        "many": t["many"],
        "ocr": asked.get("ocr"),
        "reviewBelow": below if below is not None else t["reviewBelow"],
        # The name travels with the read, so a workflow's Extract step records it on the file.
        "documentType": {
            "id": t["id"],
            "version": t["version"],
            **({"name": t["name"]} if t.get("name") else {}),
        },
        **({"classification": asked["classification"]} if asked.get("classification") else {}),
        **({"templates": [*t["templates"]]} if t.get("templates") else {}),
        **({"checks": [*t["checks"]]} if t.get("checks") else {}),
        **({"pageImages": True} if t.get("pageImages") else {}),
        **({"instructions": t["instructions"]} if t.get("instructions") else {}),
        **({"readingTier": tier} if tier else {}),
        **({"pages": asked["pages"]} if asked.get("pages") is not None else {}),
    }


def page_list(value: JsonValue) -> list[int]:
    """Page numbers to read, sorted: a list of distinct whole numbers from 1."""
    if not isinstance(value, list) or not value:
        raise InvalidRequestError("pages is a list of at least one page number")
    numbers: list[int] = []
    for n in cast(list[JsonValue], value):
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            raise InvalidRequestError("pages holds page numbers from 1")
        numbers.append(n)
    if len(set(numbers)) != len(numbers):
        raise InvalidRequestError("pages names a page twice")
    return sorted(numbers)


def _called_tier(body: Json) -> str | None:
    """The tier the call itself asks: readingTier, else its deprecated alias pageImages (true means accurate)."""
    if body.get("readingTier") in TIERS:
        return str(body["readingTier"])
    return ACCURATE if body.get("pageImages") is True else None


def _asked(request: Json) -> str | None:
    """The tier a stored request asks: its readingTier, else accurate for pageImages on a read stored before tiers."""
    if request.get("readingTier") in TIERS:
        return str(request["readingTier"])
    return ACCURATE if request.get("pageImages") else None


def answer_of(row: ExtractionRow) -> Json:
    """What a caller reads: the id and status, then the scored answer once done (or what the file had when it could
    not be read), or the error once failed."""
    out: Json = {"id": row.id, "revision": row.revision, "fileId": row.file_id, "status": row.status}
    if row.status in ("done", "unreadable") and row.result is not None:
        out |= {"outcome": row.outcome, **row.result}
        if isinstance(reason := out.get("reason"), dict) and reason.get("details"):
            # The details of a reason are not part of the answer.
            out["reason"] = {k: v for k, v in cast(Json, reason).items() if k != "details"}
    if row.status == "failed":
        out["error"] = {"code": row.error_code, "message": _error_words(row.error), **_error_extra(row)}
    if row.request.get("documentType"):
        out["documentType"] = row.request["documentType"]
    if row.request.get("classification"):
        out["classification"] = row.request["classification"]
    return out


# A failed read answers its fixed sentence and code, whatever form its row is in.
_SAID = " It said: "
SCHEMA_ERROR = "schema_error"


def _error_words(stored: str | None) -> str | None:
    """A failed read's fixed sentence, as a person reads it."""
    return stored.split(_SAID, 1)[0] if stored else stored


# What a failed read's stored result may add to its error: named here, so nothing else a row holds is ever copied.
_ERROR_EXTRAS = ("details",)


def _error_extra(row: ExtractionRow) -> Json:
    """What a failed read's error carries beside its code and sentence (a rejected check's name); never the details of
    a reply that did not fit, which quote the reply."""
    extra = {k: v for k, v in (row.result or {}).items() if k in _ERROR_EXTRAS}
    if row.error_code == SCHEMA_ERROR:
        extra.pop("details", None)
    return extra


PLACEHOLDER_VALUE = "That value is how masked personal data is shown, not a value. Type the value itself."


def _a_person(who: Who) -> bool:
    """Whether the caller is a person, not a service or an API key."""
    return who.person is not None and who.person.kind == "person"


def no_placeholder(who: Who, masked: bool, value: JsonValue) -> None:
    """A value typed by a reader of masked values holds no placeholder: what they read shows one where the value is,
    and saving it back would replace the value. From any other person a value that is a placeholder and nothing else
    is refused too, since the team may have shown it to them masked a moment ago; a text that holds one among other
    words is what they meant. A service and an API key read real values, so what they send is saved as sent."""
    if masked:
        _refuse_placeholders(value)
    elif _a_person(who):
        _refuse_placeholders(value, alone=True)


# Said to a person who reads masked values and names the fields to read in the request. It is no decision about access:
# they may read the file, and with any saved document type. A read with no saved type answers such a reader its
# envelope alone (`masking.envelope`), which is what keeps the values from them; this only stops a read being paid for
# whose answer they would get empty.
OWN_FIELDS_HIDDEN = (
    "Your team hides personal data, so the values of fields you name yourself would be hidden from you. "
    "Read the file with a saved document type."
)
# A change may only name what is in the answer its caller gets: said whatever field or record was named.
NOTHING_TO_CHANGE = (
    "This read shows you no fields, so there is nothing to change. Read the file with a saved document type."
)
# Confirming says "I checked this value": said of a value its caller is not shown, it would be said unseen.
CONFIRM_HIDDEN = "Some of these values are hidden from you, so you can't confirm them. Someone who sees them can."


def typed(request: Json) -> bool:
    """Whether a read's fields are a saved document type's, or it is a detect read that found no sure kind and so has
    no fields at all. Any other read's fields were worded by the request or the model."""
    return bool(request.get("documentType") or request.get("detect"))


def _as_seen(answer: Json, row: ExtractionRow | None) -> Json:
    """`answer` as a person in a team that masks personal data reads it. What kind of read it is, is decided once,
    from the request its `row` was made with. A read with a saved document type goes through `masking.seen`, its
    fields judged by the definitions it was read with. A read with no saved type has no definition that says which
    field is personal data, so it answers its envelope only (`masking.envelope`). A copy, since the answer's objects
    are the stored result's, which a change saves."""
    if row is None or not typed(row.request):
        return envelope(answer)
    return seen("Extraction", answer, protected([fields_of(row.request)]))


def read_as_seen(row: ExtractionRow) -> Json:
    """The read `row` holds as a person in a team that masks personal data reads it."""
    return _as_seen(answer_of(row), row)


def _refuse_placeholders(value: JsonValue, *, alone: bool = False) -> None:
    """A value a person types holds no mask placeholder: the masked view they read shows [SSN] where the number is,
    and saving it back would replace the real value with the placeholder. With `alone`, only a text that is a
    placeholder and nothing else is refused."""
    if isinstance(value, str):
        if value.strip() in PLACEHOLDERS if alone else holds_placeholder(value):
            raise InvalidRequestError(PLACEHOLDER_VALUE)
    elif isinstance(value, list):
        for v in value:
            _refuse_placeholders(v, alone=alone)
    elif isinstance(value, dict):
        for v in value.values():
            _refuse_placeholders(v, alone=alone)


def _fields_at(answer: Json, record: int | None) -> Json | None:
    target: JsonValue = answer
    if record is not None:
        records = answer.get("records")
        target = records[record] if isinstance(records, list) and record < len(records) else None
    fields = target.get("fields") if isinstance(target, dict) else None
    return fields if isinstance(fields, dict) else None


def _stored_and_shown(row: ExtractionRow, record: int | None) -> tuple[Json, Json] | None:
    """The fields of a read (or of one of its records) as stored and as a masking team reads them (`_as_seen`); None
    when the read has no such record, which the change itself then refuses."""
    stored = answer_of(row)
    kept, shown = _fields_at(stored, record), _fields_at(_as_seen(stored, row), record)
    return None if kept is None or shown is None else (kept, shown)


def _hidden_from(row: ExtractionRow, record: int | None, *, lines: bool = False) -> frozenset[str]:
    """The paths of the leaves and cells of a read (or of one of its records) whose value a reader of masked values
    is not shown as stored, decided from the answer that reader gets; with `lines`, those whose quoted line is not
    shown as stored as well. A record the read does not have hides nothing here; the change itself refuses it."""
    seen = _stored_and_shown(row, record)
    if seen is None:
        return frozenset()
    stored, shown = seen
    read = dict(result.walked(shown))
    return frozenset(
        path for path, leaf in result.walked(stored) if _shown_of(leaf, lines) != _shown_of(read.get(path, {}), lines)
    )


def _shown_of(leaf: Json, lines: bool) -> tuple[JsonValue, JsonValue]:
    """A leaf's value, and with `lines` the line quoted for it."""
    return leaf.get("value"), json_object(leaf.get("citation")).get("quote") if lines else None


def _under(path: str, parents: Sequence[str]) -> bool:
    """Whether `path` is one of `parents` or a leaf or cell under one (a group's or a list's path)."""
    return any(path == p or path.startswith((f"{p}.", f"{p}[")) for p in parents)


def _untouched(fields: tuple[Json, Json] | None, path: str, value: JsonValue) -> bool:
    """Whether `value`, sent for the leaf at `path`, is the placeholder that leaf's stored value is shown as, and not
    the stored value itself: the masked view sent back unchanged."""
    if fields is None or not isinstance(value, str) or not holds_placeholder(value):
        return False
    stored, shown = fields
    try:
        real, masked = _one_leaf(stored, path).get("value"), _one_leaf(shown, path).get("value")
    except InvalidRequestError:
        return False
    return value == masked and value != real


@dataclass
class Extractor:
    files: Files
    store: ExtractionsStore
    models: Models | None
    floors: Floors | None
    alias: str = ALIAS
    types: TypeResolver | None = None
    # The stored readings extraction reads; without them (a test app) each extraction reads the file itself.
    readings: Readings | None = None
    # The team's pageImages policy; without it no read sends a page image.
    page_image_policy: PageImagePolicy | None = None
    upright_timeout_s: float = Settings.model_fields["documents_upright_timeout_s"].default
    # The team's readingTier policy; without it a read with no tier of its own goes by pageImages alone.
    reading_tier_policy: ReadingTierPolicy | None = None
    # The team's masking of personal data in what people see; without it, masked.
    masking: MaskingPolicy | None = None
    # The team's extractRetries and extractAfterRetry; without it a reply that ended early is asked once more and then
    # goes to a person.
    retry_policy: RetryPolicy | None = None
    # The team's confirmNeedsRequired; without it only a read no reply answered holds Confirm for its required fields.
    required_policy: RequiredPolicy | None = None
    # The most tokens the ask after a cut-off reply may write (OPS_EXTRACT_RETRY_OUTPUT_TOKENS).
    retry_output_tokens: int = Settings.model_fields["extract_retry_output_tokens"].default
    # A second reader and a judge for the fields in doubt (ops_documents.second_read); off, the first read stands.
    second_opinion: bool = True
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    _pending: Pending = field(default_factory=Pending)
    # The process's job loop, the readings' own when there are readings, so one set of slots serves both.
    runner: JobRunner | None = None

    def __post_init__(self) -> None:
        # The readings transcribe pages with this extractor's model client, so one key pays for every model call.
        if self.readings is not None and self.readings.models is None:
            self.readings.models = self.models
        if self.runner is None:
            self.runner = (
                self.readings.jobs
                if self.readings is not None
                else JobRunner(jobs_for(self.store.engine, worker_name()))
            )
        self.runner.register(EXTRACTION, self._job)

    @property
    def jobs(self) -> JobRunner:
        if self.readings is not None:
            return self.readings.jobs
        assert self.runner is not None
        return self.runner

    async def ask(
        self,
        who: Who,
        file_id: str,
        body: Json,
        *,
        idempotency_key: str | None = None,
        inline: bool = False,
        segment: str | None = None,
    ) -> tuple[int, Json]:
        """(200, the answer) when it ran now or had already finished, (202, its id and status) when it runs later.
        `inline` runs it now whatever the file's size (a document type's test, already running as a task). A request
        naming `documentTypeId` reads with that type's version (the newest when `version` is not given); one asking
        `detect` classifies the file over the team's types first, and reads with the kind it found, or
        answers outcome unknown, for a person, when no kind fits or the model is less sure than the floor. A person in
        a team that masks personal data gets the answer masked (`sees_masked`); the stored answer stays real."""
        status, answer = await self._ask(
            who, file_id, body, idempotency_key=idempotency_key, inline=inline, segment=segment
        )
        # After the work, once nothing is open: the policy is read by platform-service, which no row waits on.
        if not await self.sees_masked(who):
            return status, answer
        # The kind of read is the stored request's, which a detected type or a held key decides, not this body.
        return status, _as_seen(answer, await self._row_of(answer))

    async def _ask(
        self,
        who: Who,
        file_id: str,
        body: Json,
        *,
        idempotency_key: str | None = None,
        inline: bool = False,
        segment: str | None = None,
    ) -> tuple[int, Json]:
        """`ask`'s answer as stored, whoever asked."""
        if body.get("fields") and not body.get("documentTypeId") and await self.sees_masked(who):
            # Asked first, with nothing open: a refused call reads nothing and writes no row.
            raise InvalidRequestError(OWN_FIELDS_HIDDEN)
        # Checked first, so a refused call pays for no classification and writes no row.
        if _called_tier(body) == ACCURATE:
            await self.accurate_allowed(who)
        if body.get("detect") and not body.get("documentTypeId") and not body.get("fields"):
            if idempotency_key is not None:
                held = await self.store.held(_key_hash(who, idempotency_key))
                if held is not None and held.status != "failed":
                    # The held read's file, not the body's: this branch compares no request hash, so the key alone
                    # reaches the first answer, which only a person who may still read that file may see again.
                    await self.files.readable(who, held.file_id)
                    # A retried step reads the first answer; it never pays for a second classification.
                    return (200 if held.status not in ("queued", "running") else 202), answer_of(held)
            file = await self.files.readable(who, file_id)
            found = await self.classify(who, file, ocr=body.get("ocr") is not False)
            if found["typeId"] is None or found["needsReview"]:
                return 200, await self._unknown(who, file, found, body, idempotency_key)
            kept = {k: v for k, v in body.items() if k not in ("detect", "version")}
            typed: Json = {"documentTypeId": found["typeId"], "classification": found}
            body = kept | typed
        # Imported here: document_types imports this module.
        from ops_documents.document_types import may_show_pages  # noqa: PLC0415

        may_show_pages(who, asked=bool(body.get("pageImages")) and not body.get("documentTypeId"))
        called = _called_tier(body)
        saved = bool(body.get("documentTypeId"))
        if saved:
            if self.types is None:
                raise InvalidRequestError("document types are not served here")
            version = body.get("version")
            if version is not None and (isinstance(version, bool) or not isinstance(version, int)):
                raise InvalidRequestError("version is a whole number")
            body = version_body(await self.types.resolve(who, str(body["documentTypeId"]), version), body)
        elif called:
            body = {**body, "readingTier": called}
        request = request_of(body, saved=saved)
        row = await self.files.readable(who, file_id)
        extraction_id = f"ext_{uuid.uuid4().hex[:16]}"
        # The asked tier only; the team's part is resolved when the read runs and kept on its result, so a policy
        # change never makes a retried key a different request.
        request_hash = sha(json.dumps({"file": file_id, **request}, sort_keys=True))
        key = idempotency_key if idempotency_key is not None else extraction_id
        # Gate: the row saved, or the one the key holds queued again, committed before the file is read or a task
        # picks it up.
        async with isolation.request_transaction():
            held = await self.store.insert(
                {
                    "id": extraction_id,
                    "tenant_id": who.tenant_id,
                    "team": who.team,
                    "file_id": file_id,
                    "file_digest": row.digest or "",
                    "request": request,
                    "schema_digest": sha(json.dumps(request["fields"], sort_keys=True)),
                    "alias": self.alias,
                    "status": "queued",
                    "attempts": 0,
                    "key_hash": _key_hash(who, key),
                    "request_hash": request_hash,
                    "type_id": an_object(request.get("documentType") or {}, "documentType").get("id"),
                    "asked_by": who.actor,
                    "asked_at": self.clock(),
                    "segment_id": segment,
                }
            )
            # A retry after the floor or the model was out of reach runs it again; a schema error or a missing page
            # stays the answer.
            again = (
                held.id != extraction_id
                and held.request_hash == request_hash
                and held.status == "failed"
                and held.error_code not in FINAL_ERRORS
            )
            # A read run in the background is tried at most MAX_TRIES times however often it is asked for: its job
            # counts the tries, and once they are used the failure is the answer, with that reason saved.
            if again and held.error_code != TOO_MANY_TRIES_CODE and await self.store.tries_used(held) >= MAX_TRIES:
                await self.store.finish(
                    held.id, status="failed", at=self.clock(), error_code=TOO_MANY_TRIES_CODE, error=TOO_MANY_TRIES
                )
                held, again = await self._row(who.tenant_id, held.id), False
            elif again and held.error_code == TOO_MANY_TRIES_CODE:
                again = False
            if again:
                held = await self.store.requeue(held.id)
        if held.id != extraction_id and not again:
            if held.request_hash != request_hash:
                raise IdempotencyConflictError("this Idempotency-Key was used for a different extraction")
            return (200 if held.status not in ("queued", "running") else 202), answer_of(held)
        try:
            pages = None
            # A file read as drawn pages is queued (202) unless asked inline, since drawing takes the converter seconds;
            # only a request that switches page images on is drawn here, so every other caller keeps its 200.
            drawn = (
                self.readings is not None and self.readings.reads_as_pages(row) and _asked(request) == ACCURATE
                and await self._sees_pages(who, request)
            )  # fmt: skip
            if inline and drawn and self.readings is not None:
                row = await self.readings.as_pages(who, row)
            if inline or (row.size <= SYNC_BYTES and not drawn):
                pages = await self._pages(who, row, request)
                _within_file(request, pages)
            if not inline and (pages is None or pages.count > SYNC_PAGES):
                await self._later(held)
                return 202, answer_of(held)
            assert pages is not None  # parsed above whenever the extraction runs now
            return 200, answer_of(await self._run(held, row, pages))
        except ReadingError as e:
            return 200, answer_of(await self._unreadable(held, e))
        except BaseException as e:
            # A read this request started and did not finish (an error, the request cancelled, its task not
            # started) is settled as failed, not left queued or running: a retry with the same key then runs again
            # now, where a pending row would answer 202 until a restart resumed it.
            await self._cut_off(held.id, e)
            raise

    async def _tier(self, who: Who, asked: JsonValue) -> Json:
        """{asked, used, reason}: the call's or the type version's tier, else the team's readingTier, else accurate
        where the team's pageImages policy allows it; accurate the policy does not allow reads fast, with the reason."""
        if asked is None and self.reading_tier_policy is not None:
            asked = await self.reading_tier_policy.tier(who.tenant_id, who.team)
        if asked == FAST:
            return {"asked": FAST, "used": FAST}
        if await self._images_allowed(who):
            return {"asked": asked, "used": ACCURATE}
        return {"asked": asked, "used": FAST, **({"reason": IMAGES_OFF} if asked == ACCURATE else {})}

    async def used_tier(self, who: Who, asked: str | None) -> str:
        """The tier a read runs at when the call or the type version names `asked`; the team's for None."""
        return str((await self._tier(who, asked))["used"])

    def calls_of_a_read(self, *, many: bool) -> tuple[int, int]:
        """The model calls one read of a file's fields makes when its readers agree and every check passes, and the
        most it makes. Accurate adds one call a page, and a filled form or a matched template makes none of the
        first. A read of several records has one reader and no re-read (`_asks`)."""
        asks = 2 + max(int(r) for r in RETRIES)
        if many:
            return 1, asks
        # The re-read of the fields a rule refused; then the second reader, its judge and the judge of a failed check.
        return (2, asks + 4) if self.second_opinion else (1, asks + 1)

    async def accurate_allowed(self, who: Who) -> None:
        """Refuses a call naming accurate: 400 where the team's pageImages policy is off, 503 where platform-service
        could not say, since the caller's request is not what is wrong then."""
        policy = self.page_image_policy
        if isinstance(policy, PlatformPageImages):
            state = await policy.read(who.tenant_id, who.team)
            if state is None:
                raise PolicyUnreadError(IMAGES_UNREAD)
        else:
            state = policy is not None and await policy.allowed(who.tenant_id, who.team)
        if not state:
            raise InvalidRequestError(IMAGES_REFUSED)

    async def _images_allowed(self, who: Who) -> bool:
        policy = self.page_image_policy
        return policy is not None and await policy.allowed(who.tenant_id, who.team)

    async def _cut_off(self, extraction_id: str, cause: BaseException) -> None:
        """Settles a still-pending extraction as failed. Shielded, so a second cancel cannot leave it half settled,
        and a failure to settle is logged rather than raised over the cause."""
        log.info("extraction cut off", extra={"extraction": extraction_id, "cause": type(cause).__name__})
        code, error = _failure_of(cause)

        async def settle() -> None:
            row = await self.store.get(extraction_id)
            if row is not None and row.status in ("queued", "running"):
                await self.store.finish(extraction_id, status="failed", at=self.clock(), error_code=code, error=error)

        try:
            await asyncio.shield(settle())
        except Exception as e:
            log.warning("extraction_not_settled", extraction=extraction_id, error=str(e))

    async def classify(self, who: Who, file: FileInfo, *, ocr: bool) -> Json:
        """Which of the team's document types the file is (the model's answer over each type's name and
        description): {typeId, name, confidence, reason, needsReview, floor}; typeId null when none fits."""
        if self.types is None:
            raise InvalidRequestError("document types are not served here")
        if self.models is None:
            raise StateError("documents-service has no models-service key")
        types = await self.types.list(who)
        floor = await self.floors.floor(who.tenant_id, who.team) if self.floors is not None else DEFAULT_FLOOR
        pages = await self._pages(who, file, {"ocr": ocr})
        if not types or not pages.texts:
            why = "The team has no document types." if not types else "The file has no readable text."
            return classify.classification({"reason": why}, types, floor)
        ids = [str(t["id"]) for t in types]
        schema = classify.schema(ids)
        user = classify.prompt(types, pages.texts)
        run = f"cls_{uuid.uuid4().hex[:16]}"
        try:
            answer = await self.models.structured(
                classify.SYSTEM, user, schema, run=run, step="classify", tenant=who.tenant_id
            )
        except ModelCallError as e:
            # A reply that held no answer names no type, so the file goes to a person; an outage still fails.
            if e.code not in ENDINGS:
                raise
            return classify.classification({"reason": REFUSALS[e.code][1]}, types, floor)
        if prompt.schema_errors(answer, schema):
            return classify.classification({"reason": "The model's answer named no listed type."}, types, floor)
        # The schema check above proves an object.
        return classify.classification(an_object(answer, "the model's answer"), types, floor)

    async def _unknown(self, who: Who, file: FileInfo, found: Json, body: Json, idempotency_key: str | None) -> Json:
        """A detect read whose kind is unknown or doubtful: recorded done with outcome unknown and no fields, so the
        workflow sends it to a person instead of reading it with the wrong type's fields."""
        request: Json = {
            "fields": [],
            "many": False,
            "ocr": body.get("ocr") is not False,
            "reviewBelow": None,
            "detect": True,
            "classification": found,
        }
        extraction_id = f"ext_{uuid.uuid4().hex[:16]}"
        key = idempotency_key if idempotency_key is not None else extraction_id
        # Saved, finished and read back in one transaction: nothing is asked between them.
        async with isolation.request_transaction():
            held = await self.store.insert(
                {
                    "id": extraction_id,
                    "tenant_id": who.tenant_id,
                    "team": who.team,
                    "file_id": file.id,
                    "file_digest": file.digest or "",
                    "request": request,
                    "schema_digest": sha("[]"),
                    "alias": self.alias,
                    "status": "queued",
                    "attempts": 0,
                    "key_hash": _key_hash(who, key),
                    "request_hash": sha(json.dumps({"file": file.id, **request}, sort_keys=True)),
                    "type_id": None,
                    "asked_by": who.actor,
                    "asked_at": self.clock(),
                }
            )
            if held.id != extraction_id:
                return answer_of(held)
            result: Json = {"fileId": file.id, "fields": {}, "needsReview": ["documentType"], "classification": found}
            await self.store.finish(extraction_id, status="done", outcome="unknown", result=result, at=self.clock())
            return answer_of(await self._row(who.tenant_id, extraction_id))

    async def get(self, who: Who, extraction_id: str) -> Json | None:
        row = await self._held(who, extraction_id)
        return None if row is None else await self._shown(who, row)

    async def _held(self, who: Who, extraction_id: str) -> ExtractionRow | None:
        """The team's extraction, once `who` may read its file: an extraction holds the file's fields, so every route
        that shows or changes one asks Files the same check the read's start asked (403 or 404 from Files), as a
        split's routes do. The row is read and its transaction closed before Files is asked."""
        row = await self.store.get(extraction_id)
        if row is None or row.team != who.team:
            return None
        await self.files.readable(who, row.file_id)
        return await self._carried(row)

    async def _carried(self, row: ExtractionRow) -> ExtractionRow:
        """An extraction still waiting whose job failed (its worker was lost too often) ends failed with the job's
        reason, as a reading does (`Readings._carried`), so the person and the workflow step waiting on it see why."""
        if row.status not in ("queued", "running") or (why := await self.store.job_failed(row)) is None:
            return row
        await self.store.finish(row.id, status="failed", at=self.clock(), error_code=WORKER_LOST, error=why)
        return await self._row(row.tenant_id, row.id)

    async def _shown(self, who: Who, row: ExtractionRow, *, masked: bool | None = None) -> Json:
        """The extraction's answer with its corrections, as `who` reads it; the caller has been through `_held`.
        `masked` is `sees_masked(who)` when the caller has asked it already, so one request asks the policy once."""
        out = answer_of(row)
        out["corrections"] = await self._corrections(row)
        if masked is None:
            masked = await self.sees_masked(who)
        return _as_seen(out, row) if masked else out

    async def _corrections(self, row: ExtractionRow) -> JsonList:
        """The read's corrections as an answer carries them, in the order made."""
        return [
            {
                "field": k.field,
                "action": k.action,
                "record": k.record,
                "original": k.original,
                "originalConfidence": k.original_confidence,
                "corrected": k.corrected,
                "correctedBy": k.corrected_by,
                "correctedAt": k.corrected_at.isoformat(),
            }
            for k in await self.store.corrections(row.id)
        ]

    async def for_file(self, who: Who, file_id: str, params: ListParams, *, masked: bool) -> ListPage:
        """One page of the team's extractions of a file it can see, newest first (the file page's Fields tab). `masked`
        is `sees_masked(who)`, asked by the route before this reads its first row, as no other service is asked once the
        route's transaction is open."""
        await self.files.readable(who, file_id)
        rows, page = await self.store.for_file(who.team, file_id, params)
        page["data"] = [read_as_seen(r) if masked else answer_of(r) for r in rows]
        return page

    async def correct(
        self,
        who: Who,
        extraction_id: str,
        key: str,
        value: JsonValue,
        *,
        record: int | None = None,
        path: str | None = None,
        revision: int | None = None,
    ) -> Json | None:
        """A checker's value for one field of a done extraction, or for one leaf or cell under it (`path`). The answer
        then carries the corrected value, and the correction row keeps the original value and confidence, so a
        correction never erases what was extracted."""
        masked = await self.sees_masked(who)
        leaf_path = path or key
        if rules.root(leaf_path) != key:
            raise InvalidRequestError(f"path {leaf_path} is not under the field {key}")
        no_placeholder(who, masked, value)

        def change(fields: Json, request: Json) -> list[Change]:
            original = _one_leaf(fields, leaf_path)
            before = dict(original)
            original.pop("rejected", None)
            original.update(value=value, corrected=True, needsReview=False)
            return [(leaf_path, "set", before.get("value"), value, _confidence(before), before)]

        return await self._change(
            who, extraction_id, change, record=record, revision=revision, value=value, masked=masked
        )

    async def correct_many(
        self,
        who: Who,
        extraction_id: str,
        values: Sequence[tuple[str, int | None, JsonValue]],
        *,
        checked: bool = False,
    ) -> Json | None:
        """Values a person typed over a read (path, record, value), saved per record through `_change`, so each record
        gets its correction rows, its checks worked out again and one extraction.corrected event. A value equal to the
        stored one is skipped, so a repeat adds no rows. `checked`: the person checked the whole read, so every other
        leaf is kept as it is and marked confirmed, and nothing in it waits for a person. A person in a team that masks
        personal data may send back the record as they read it with one value changed: a value that is the placeholder
        its own stored value is shown as was not touched, so it is left out and the stored value stays
        (`_without_untouched`). Any other placeholder such a person sends is refused, and so is a save that holds
        nothing else."""
        masked = await self.sees_masked(who)
        sent = len(values)
        if masked:
            # Only a reader of masked values sends a placeholder back unmeant; anyone else typed what they sent.
            values = await self._without_untouched(who, extraction_id, values)
        no_placeholder(who, masked, [v for _, _, v in values])
        if sent and not values and not checked:
            raise InvalidRequestError(PLACEHOLDER_VALUE)
        by_record: dict[int | None, list[tuple[str, JsonValue]]] = {}
        for path, record, value in values:
            by_record.setdefault(record, []).append((path, value))
        hidden: dict[int | None, frozenset[str]] = {}
        if masked or (checked and not by_record):
            row = await self._held(who, extraction_id)
            if row is None:
                return None
            records = (row.result or {}).get("records")
            if checked and not by_record:
                by_record = {i: [] for i in range(len(records))} if isinstance(records, list) else {None: []}
            if masked and row.result is not None:
                hidden = {record: _hidden_from(row, record) for record in by_record}
            # Checked says every value of the record was looked at, so one hidden value refuses it, unless this call
            # types over it. Before any record is changed, so a refused check leaves every record as kept.
            if checked and any(
                hidden.get(record, frozenset()) - {path for path, _ in sent} for record, sent in by_record.items()
            ):
                raise InvalidRequestError(CONFIRM_HIDDEN)

        def change_of(record: int | None, typed: list[tuple[str, JsonValue]]) -> Callable[[Json, Json], list[Change]]:
            unseen = hidden.get(record, frozenset())

            def change(fields: Json, request: Json) -> list[Change]:
                out: list[Change] = []
                for path, value in typed:
                    leaf = _one_leaf(fields, path)
                    # A repeat of the stored typed value adds nothing, for a caller who is shown that value.
                    if leaf.get("value") == value and leaf.get("corrected") and path not in unseen:
                        continue
                    before = dict(leaf)
                    leaf.pop("rejected", None)
                    leaf.update(value=value, corrected=True, needsReview=False)
                    out.append((path, "set", before.get("value"), value, _confidence(before), before))
                if checked:
                    for path, leaf in result.walked(fields):
                        if leaf.get("needsReview") and not leaf.get("corrected"):
                            leaf.update(confirmed=True, needsReview=False)
                            out.append((path, "confirm", leaf.get("value"), leaf.get("value"), _confidence(leaf), None))
                return out

            return change

        shown: Json | None = None
        for record, typed in by_record.items():
            shown = await self._change(
                who, extraction_id, change_of(record, typed), record=record, revision=None, masked=masked
            )
            if shown is None:
                return None
        return shown if shown is not None else await self.get(who, extraction_id)

    async def _without_untouched(
        self, who: Who, extraction_id: str, values: Sequence[tuple[str, int | None, JsonValue]]
    ) -> Sequence[tuple[str, int | None, JsonValue]]:
        """`values` without each one that is the placeholder its stored value is shown as (`_as_seen`): the masked
        view sent back as read. The row is read only when a placeholder was sent, through `_held` as every correction
        reads it; another team's extraction leaves the values as sent, and the change then answers as it always has."""
        if not any(isinstance(v, str) and holds_placeholder(v) for _, _, v in values):
            return values
        row = await self._held(who, extraction_id)
        if row is None or row.result is None:
            return values
        seen: dict[int | None, tuple[Json, Json] | None] = {}
        kept: list[tuple[str, int | None, JsonValue]] = []
        for path, record, value in values:
            if record not in seen:
                seen[record] = _stored_and_shown(row, record)
            if not _untouched(seen[record], path, value):
                kept.append((path, record, value))
        return kept

    async def confirm(
        self, who: Who, extraction_id: str, paths: list[str], *, revision: int, record: int | None = None
    ) -> Json | None:
        """Leaves and cells a person checked and found right, kept as they are and marked confirmed; a group's or a
        list's path confirms everything under it."""
        masked = await self.sees_masked(who)

        def change(fields: Json, request: Json) -> list[Change]:
            out: list[Change] = []
            for p in paths:
                found = _results(fields, p)
                leaves = [r for _, r in result.walked({"_": found})]
                for r in leaves:
                    r.pop("rejected", None)
                    r.update(confirmed=True, needsReview=False)
                low = min((_confidence(r) for r in leaves), default=0.0)
                out.append((p, "confirm", found.get("value"), found.get("value"), low, None))
            return out

        mode = (
            DEFAULT_REQUIRED
            if self.required_policy is None
            else await self.required_policy.mode(who.tenant_id, who.team)
        )
        return await self._change(
            who, extraction_id, change, record=record, revision=revision, required=mode, masked=masked,
            confirms=paths,
        )  # fmt: skip

    async def add_row(
        self, who: Who, extraction_id: str, list_path: str, index: int, cells: Json, *, revision: int,
        record: int | None = None,
    ) -> Json | None:  # fmt: skip
        """A row a reader missed, put at `index` of the list, each cell marked corrected; a column the list does not
        have is refused."""
        masked = await self.sees_masked(who)
        no_placeholder(who, masked, cells)

        def change(fields: Json, request: Json) -> list[Change]:
            listed = _a_list(fields, list_path)
            rows = a_list(listed["rows"], list_path)
            if index > len(rows):
                raise InvalidRequestError(f"{list_path} has {len(rows)} rows; a row goes at {len(rows)} at most")
            columns = [c["key"] for c in shapes.children(_definition(fields_of(request), list_path))]
            if unknown := sorted(set(cells) - set(columns)):
                raise InvalidRequestError(f"{list_path} has no column {', '.join(unknown)}")
            given: Json = {
                c: {"value": cells.get(c), "extractedValue": None, "confidence": None, "needsReview": False,
                    "citation": None, "corrected": True}
                for c in columns
            }  # fmt: skip
            rows.insert(index, {"quote": None, "page": None, "cells": given})
            return [(f"{list_path}[{index}]", "add_row", None, {c: cells.get(c) for c in columns}, 0.0, None)]

        return await self._change(who, extraction_id, change, record=record, revision=revision, masked=masked)

    async def remove_row(
        self, who: Who, extraction_id: str, list_path: str, index: int, *, revision: int, record: int | None = None
    ) -> Json | None:
        """A row that is not on the document, taken out of its list; the correction keeps the row as its original."""
        masked = await self.sees_masked(who)

        def change(fields: Json, request: Json) -> list[Change]:
            rows = a_list(_a_list(fields, list_path)["rows"], list_path)
            if index >= len(rows):
                raise InvalidRequestError(f"{list_path} has no row {index}")
            cells = json_object(json_object(rows.pop(index)).get("cells"))
            low = min((_confidence(json_object(c)) for c in cells.values()), default=0.0)
            plain = {k: json_object(c).get("value") for k, c in cells.items()}
            return [(f"{list_path}[{index}]", "remove_row", plain, None, low, None)]

        return await self._change(who, extraction_id, change, record=record, revision=revision, masked=masked)

    async def _change(
        self,
        who: Who,
        extraction_id: str,
        change: Callable[[Json, Json], list[Change]],
        *,
        record: int | None,
        revision: int | None,
        value: JsonValue = None,
        required: str | None = None,
        masked: bool | None = None,
        confirms: Sequence[str] = (),
    ) -> Json | None:
        """Every correction's one path: the team's done extraction (None for another team's, so it answers 404 before
        anything else is told, and a refusal from Files, as for a read, before it is changed), the change made to its
        answer, the checks and the verdict worked out again with no model call, and the answer, its correction rows
        and one extraction.corrected event written against `revision` in one transaction. `required` is the team's
        confirmNeedsRequired choice for a call that must wait until the required fields have a value (Confirm)."""
        row = await self._held(who, extraction_id)
        if row is None:
            return None
        if row.status != "done" or row.result is None:
            raise StateError(f"{extraction_id} is {row.status}; only a done extraction is corrected")
        answer = row.result
        shown = _as_seen(answer, row) if masked else answer
        if "fields" not in shown and "records" not in shown:
            # Said before the record is looked for.
            raise InvalidRequestError(NOTHING_TO_CHANGE)
        hidden = _hidden_from(row, record) if masked else frozenset[str]()
        unread = _hidden_from(row, record, lines=True) if masked else hidden
        if confirms and any(_under(path, confirms) for path in hidden):
            # As above, from the answer the caller gets and before the record and its fields are looked at.
            raise InvalidRequestError(CONFIRM_HIDDEN)
        many = "records" in answer
        if many != (record is not None):
            raise InvalidRequestError("record names the record to correct, for an extraction of several records only")
        # Each read is the stored object itself, so the changes below land in the answer that is saved.
        records = a_list(answer["records"], "records") if many else []
        if many:
            if record is None or record >= len(records):
                raise InvalidRequestError(f"there is no record {record}")
            target = an_object(records[record], f"record {record}")
        else:
            target = answer
        fields = an_object(target["fields"], "fields")
        asked = fields_of(row.request)
        held = required is not None and (required == "every" or bool(answer.get("reason")))
        # On the values as stored, before the call changes anything: a person's typed values count, and a refusal names
        # every empty required field, not the ones under the paths this call sent.
        if held and (empty := required_empty(asked, rules.plain(fields))):
            raise RequiredFieldsEmptyError(empty)
        made = change(fields, row.request)
        if not made:
            # Nothing differs from what is stored (a repeat of the same typed values): no rows, no event.
            return await self._shown(who, row, masked=masked)
        result.replained(fields, asked)
        outcome: str | None = None
        if many:
            target["needsReview"] = [*result.flagged(fields)]
            an_object(target["values"], "values").update(rules.plain(fields))
            answer["needsReview"] = [i for i, r in enumerate(records) if an_object(r, f"record {i}")["needsReview"]]
        else:
            outcome = _rechecked(answer, row.request)
        now = self.clock()
        first = made[0]
        top = first[0] if first[1] == "set" and first[0] in fields else None
        before = first[5]
        try:
            await self.store.correct(
                [
                    {
                        "tenant_id": who.tenant_id,
                        "extraction_id": extraction_id,
                        "field": path,
                        "action": action,
                        "record": record,
                        "original": original,
                        "original_confidence": confidence,
                        "corrected": corrected,
                        "corrected_by": who.actor,
                        "corrected_at": now,
                    }
                    for path, action, original, corrected, confidence, _ in made
                ],
                answer,
                revision=revision,
                outcome=outcome,
                event=await self._corrected_event(who, row, answer, first[0], record),
                # Only a value put into a whole field teaches the type: a cell or a row has no line of its own to learn.
                # A field whose value or quoted line its reader is not shown teaches nothing.
                example=self._example(who, row, top, before, value, record=record)
                if top and before and top not in unread
                else None,
            )
        except RevisionChangedError as e:
            raise StateError(str(e)) from e
        return await self._shown(who, await self._row(who.tenant_id, extraction_id), masked=masked)

    def _example(
        self, who: Who, row: ExtractionRow, key: str, original: Json, value: JsonValue, *, record: int | None
    ) -> NewExample | None:
        """What a correction of a typed read teaches its type: the field, the line its value was printed on
        (the read's quote for it) and the corrected value, for the read's tenant and team. A read with fields of its
        own and no type teaches nothing, and neither does a correction whose quote does not show the corrected value:
        a wrong read often cites the wrong line (a banner every document carries), and that line paired with the right
        value would teach every later document of the type to read it."""
        doc_type = row.request.get("documentType")
        if not doc_type:
            return None
        citation = an_object(original.get("citation") or {}, f"field {key}'s citation")
        quote = citation.get("quote")
        if quote and value is not None and not isinstance(quote, str):
            # in_quote reads the quote as text: one that is not fails the correction, as it always has.
            raise TypeError(f"field {key}'s quote {quote!r} is not text")
        unknown: FieldDefinition = {"key": key}
        asked = next((f for f in fields_of(row.request) if f["key"] == key), unknown)
        if not in_quote(asked, value, quote if isinstance(quote, str) else None):
            return None
        return {
            "tenant_id": who.tenant_id,
            "id": f"ex_{uuid.uuid4().hex[:16]}",
            "team": row.team,
            "type_id": str(an_object(doc_type, "documentType")["id"]),
            "field": key,
            "line": citation.get("quote") or None,
            "value": value,
            "extraction_id": row.id,
            "record": SINGLE if record is None else record,
            "corrected_by": who.actor,
            "created_at": self.clock(),
        }

    async def _examples(self, row: ExtractionRow, fields: list[FieldDefinition]) -> list[Json]:
        """The recent examples of the read's type for the fields it asks; none for a read with no type."""
        doc_type = row.request.get("documentType")
        if not doc_type or self.types is None:
            return []
        keys = [f["key"] for f in fields]
        type_id = str(an_object(doc_type, "documentType")["id"])
        return await self.types.examples(row.tenant_id, row.team, type_id, keys, fields_of(row.request))

    async def masks(self, who: Who) -> bool:
        """Whether the caller's team sees personal data masked."""
        return True if self.masking is None else await self.masking.masks(who.tenant_id, who.team)

    async def sees_masked(self, who: Who) -> bool:
        """Whether `who` reads this team's personal data masked: a person does when the team masks it. A service and an
        API key read real values (a service token builds a Who with no person), so a workflow step, the knowledge
        index and a review read are never handed placeholders, and nothing is masked twice."""
        return _a_person(who) and await self.masks(who)

    async def _corrected_event(
        self, who: Who, row: ExtractionRow, answer: Json, key: str, record: int | None
    ) -> CorrectedEvent | None:
        """extraction.corrected, so the file's saved read follows the correction (its event workflow re-runs Save data
        on file). Only for a read of a document type, and only the file's newest one for the team: correcting an
        older read must not put it back on the file over a newer one."""
        doc_type = row.request.get("documentType")
        if not doc_type:
            return None
        newest, _ = await self.store.for_file(who.team, row.file_id, ListParams(page_size=1))
        if not newest or newest[0].id != row.id:
            return None
        doc_type = an_object(doc_type, "documentType")
        name = await self.types.name(who, str(doc_type.get("id"))) if self.types is not None else None
        payload = file_read(row.file_id, row.id, doc_type, answer, name=name) | {"field": key, "record": record}
        return {
            "tenant_id": who.tenant_id,
            "team_id": who.team,
            "name": CORRECTED_EVENT,
            "key": f"{row.id}:{uuid.uuid4().hex[:12]}",
            "payload": payload,
            "actor": who.actor,
        }

    async def resume(self) -> int:
        """After a start: every queued or running extraction has a job (one queued by an older build gets one), and
        this process claims what is due; the number unfinished."""
        pending = await self.store.pending()
        for row in pending:
            with isolation.scope(row.tenant_id, row.team):
                await self.store.queue_job(row)
        await self.jobs.pump()
        return len(pending)

    async def drain(self) -> None:
        """Waits until no extraction (or reading) runs in this process (tests and shutdown)."""
        if self.readings is not None:
            await self.readings.drain()
        else:
            await self.jobs.drain()

    async def _later(self, row: ExtractionRow) -> None:
        """Queues the extraction's job, run by whichever process claims it; this one claims now if a slot is free."""
        await self.store.queue_job(row)
        await self.jobs.pump()

    async def _job(self, job: Job) -> None:
        """One claimed extraction, as its own tenant and team: a restart picks reads up with no request behind them.
        A failure is the extraction's answer and ends the job failed; an extraction that ended or went ends its job."""
        with isolation.scope(job.tenant_id, job.team):
            row = await self.store.get(job.key)
            if row is not None and row.status in ("queued", "running"):
                # Every write of the read is fenced on the job: a worker that lost it saves nothing (LeaseLost).
                with holding(Held(self.jobs.jobs, job)):
                    await self.read(row, job.attempts)
                row = await self.store.get(job.key)
            ended = row is not None and row.status not in ("failed", "queued", "running")
            await self.jobs.jobs.finish(job, DONE if ended else FAILED, None if ended else "the extraction failed")

    async def read(self, row: ExtractionRow, tries: int) -> None:
        """The row's file read and the row settled through the store, whatever happens; a busy model is raised."""
        try:
            who = Who(tenant_id=row.tenant_id, team=row.team, actor=row.asked_by)
            file = await self.files.readable(who, row.file_id)
            # Every upload is read as pages: an office or text file is read from the PDF it is drawn into.
            readings = self.readings
            if readings is not None and readings.reads_as_pages(file) and await self._sees_pages(who, row.request):
                file = await readings.as_pages(who, file)
            pages = await self._pages(who, file, row.request)
            _within_file(row.request, pages)
            await self._run(row, file, pages, as_job=True)
        except ReadingError as e:
            await self._unreadable(row, e)
        except (Busy, LeaseLost):
            raise  # the runner makes the job wait, or drops a job another worker holds
        except Exception as e:
            if try_again(e) and tries < MAX_TRIES:
                raise  # another save went first: the runner takes the job again, its try used
            log.warning("extraction failed", extra={"extraction": row.id, "error": type(e).__name__})
            code, words = _failure_of(e)
            await self.store.finish(row.id, status="failed", at=self.clock(), error_code=code, error=words)

    async def _sees_pages(self, who: Who, request: Json) -> bool:
        """Whether the read will send page images (accurate tier, the team's policy on). Only then is an office or text
        file read from its drawing: a read from the drawing's text layer alone would lose what the file's own text
        keeps exactly (struck values, checkboxes, footnotes)."""
        if self.page_image_policy is None:
            return False
        tier = await self._tier(who, _asked(request))
        return tier["used"] == ACCURATE and await self.page_image_policy.allowed(who.tenant_id, who.team)

    async def _unreadable(self, row: ExtractionRow, e: ReadingError) -> ExtractionRow:
        """A file no reader can open (a broken PDF) settled as unreadable with the reader's reason, so the step takes
        its Unreadable path and the run page says why; any other error is a failed read a retry may get past."""
        log.info("extraction unreadable", extra={"extraction": row.id, "code": e.code, "detail": str(e)})
        async with isolation.request_transaction():
            await self.store.finish(
                row.id, status="unreadable", outcome="unreadable", at=self.clock(),
                result={"fileId": row.file_id, "reason": {"code": e.code, "message": reading_words(e.code)}},
            )  # fmt: skip
            return await self._row(row.tenant_id, row.id)

    async def page_texts(self, who: Who, file: FileInfo, *, ocr: bool = True) -> Pages:
        """The file's pages for a split's page digests: its reading's text, and for a page with next to no text what a
        model says is on it (Readings.pictures_told)."""
        reading = await self._reading(who, file, {"ocr": ocr})
        pages = _pages_of(reading)
        told = {} if self.readings is None else await self.readings.pictures_told(who, file, reading)
        return replace(pages, texts=pages.texts | told) if told else pages

    async def _pages(self, who: Who, file: FileInfo, request: Json) -> Pages:
        """The text the model reads, from the file's reading: titles, headings and each table cell on lines of their
        own, and each OCR'd word's confidence."""
        return _pages_of(await self._reading(who, file, request))

    async def _reading(self, who: Who, file: FileInfo, request: Json) -> Reading:
        settings = ocr_of(request.get("ocr"))
        if self.readings is not None:
            # A read that asks for page pictures uses the knowledge read's described pages as they were stored; any
            # other keeps the plain reading, whose OCR words carry the confidences and boxes a field's evidence needs.
            return await self.readings.of(who, file, settings, described=_asked(request) == ACCURATE)
        data = await self.files.read(who, file)
        return await asyncio.to_thread(read, data, filename=file.name, mime_type=file.mime, settings=settings)

    async def _run(self, row: ExtractionRow, file: FileInfo, pages: Pages, *, as_job: bool = False) -> ExtractionRow:
        tenant, eid = row.tenant_id, row.id
        # Gate: the row marked running and committed before anything is asked, so a read cut off part-way shows it
        # ran. Each settle below saves the answer and reads it back in one transaction, after the last outside call.
        async with isolation.request_transaction():
            if not await self.store.start(eid, self.clock()):
                return await self._row(tenant, eid)
        request = row.request
        fields = fields_of(request)
        read = str(request.get("read") or "fields")
        pages, limited = _limited(pages, request)
        many = bool(request["many"])
        # Resolved once, here, where a queued or resumed read has only its request; kept on the result with who read
        # each page, never on the request.
        who = Who(tenant_id=tenant, team=row.team, actor=row.asked_by)
        tier = await self._tier(who, _asked(request))
        tier["pages"] = markdown.readers(pages.texts, pages.ocr, vision=False)
        pictures = self._pictures(row, file, pages.layout, accurate=tier["used"] == ACCURATE)
        # Values typed into a fillable form are in no page's text, so the fields they fill are never asked of a model.
        filled: Json = {}
        if read != "propose" and not many and fields and pages.forms:
            filled = forms_map.mapped(fields, [*pages.forms], file_id=row.file_id)
            if len(filled) == len(fields):
                return await self._by_form(row, fields, filled, pages, pictures, tier=tier, limited=limited)
        layouts = entries(request.get("templates"))
        miss: Json | None = None
        # A template reads the fields the form left empty from the printed page; the form's typed values stay as read.
        if layouts and not many and pages.layout is not None and pages.texts:
            read, miss = await self._by_template(
                row, layouts, pages, pictures, tier=tier, limited=limited, filled=filled
            )
            if read is not None:
                return read
        if self.models is None:
            return await self._fail(row, "not_configured", "documents-service has no models-service key")
        usage = Usage()
        wanted = _segment_pages(request)
        pages, tier["pages"], lost = await self._markdown(row, file, pages, pictures, usage, limited=bool(limited))
        if wanted is not None:
            # A file with no pages of its own (a Word file read natively) converts whole; a segment still sees only
            # its pages, so a neighbour's values never reach its read.
            pages = replace(pages, texts={n: t for n, t in pages.texts.items() if n in wanted})
            lost = {n: code for n, code in lost.items() if n in wanted}
        if lost:
            # A page the vision model never transcribed, with no text to stand in: its fields would read as not found.
            first = min(lost)
            code, said = _page_lost(lost[first])
            named = ", ".join(str(n) for n in sorted(lost))
            where = f"Page {named} was" if len(lost) == 1 else f"Pages {named} were"
            return await self._fail(row, code, f"{where} not read. {said}", usage=usage)
        if not pages.texts:
            # No text layer and no OCR asked (or OCR found nothing): empty fields would pass as found.
            async with isolation.request_transaction():
                reason: Json = {
                    "code": "no_text",
                    "message": f"No page of the file has text to read ({pages.count} pages).",
                }
                await self.store.finish(
                    eid, status="unreadable", outcome="unreadable", at=self.clock(),
                    result={"fileId": row.file_id, "pages": pages.count, "reason": reason, "readingTier": tier},
                )  # fmt: skip
                return await self._row(tenant, eid)
        proposal: Json | None = None
        if read == "propose":
            try:
                proposal = await self._propose(row, pages, usage)
            except ModelCallError as e:
                return await self._refused(row, e, usage, as_job=as_job)
            except UnfitReply as e:
                return await self._unfit(row, e, usage)
            fields = [FIELD(f) for f in entries(proposal["fields"])]
            if not fields:
                out: Json = {
                    "fileId": row.file_id, "proposal": proposal, "fields": {}, "needsReview": [], **limited,
                    "readingTier": tier, **_ocr_warnings(tier),
                }  # fmt: skip
                _recorded(out, usage)
                tokens = (usage.input_tokens, usage.output_tokens)
                async with isolation.request_transaction():
                    await self.store.finish(
                        eid, status="done", outcome="ok", result=out, at=self.clock(), tokens=tokens
                    )
                    return await self._row(tenant, eid)
        # Only the fields the form left empty are asked, so a value typed into the form is never read again from text.
        asking = [f for f in fields if f["key"] not in filled]
        examples = await self._examples(row, asking)
        # The first reader reads the Markdown alone; the pages go to the second reader and the judge.
        system, user, schema = first_ask(asking, pages.texts, many=many, examples=examples, instructions=told(row))
        try:
            shown: list[page_images.PageImage] = []
            answer = await self._asks(
                row, system, user, schema, many=many, usage=usage, shown=shown, as_job=as_job, fields=asking
            )  # fmt: skip
            # With no platform-service configured the catalogue's default applies; a configured one that cannot be
            # read fails the extraction (FloorUnreadError), so a failed read never lowers the bar.
            reads: dict[str, Json] = {}
            took: set[str] = set()
            if not many and self.second_opinion:
                answer, reads, took = await self._second_opinion(
                    row, file, asking, an_object(answer, "the answer"), pages, pictures=pictures, usage=usage
                )
            floor = await self.floors.floor(tenant, row.team) if self.floors is not None else DEFAULT_FLOOR
        except FloorUnreadError as e:
            return await self._fail(row, "floor_unread", str(e), usage=usage)
        except UnfitReply as e:
            return await self._unfit(row, e, usage)
        except NoAnswer as e:
            return await self._unfinished(
                row, e, fields, pages, many=many, usage=usage, tier=tier, limited=limited, who=who, filled=filled,
                proposal=proposal,
            )  # fmt: skip
        except ModelCallError as e:
            return await self._refused(row, e, usage, as_job=as_job)
        outcome, out = result.scored(
            asking,
            answer,
            pages.texts,
            pages.ocr,
            file_id=row.file_id,
            many=many,
            review_below=review_below(request),
            floor=floor,
            word_confidence=pages.confidence,
        )
        if filled:
            forms_map.merged(fields, out, filled)
        if not many:
            try:
                outcome, out = await self._ruled(row, out, pages, usage, floor, pictures=pictures, took=took)
            except CheckRejected as e:
                return await self._fail(row, "check_rejected", str(e), {"details": [e.check]}, usage=usage)
            # A page the vision model transcribed was read, whatever the reading made of it.
            unread = pages.unread - pages.texts.keys()
            outcome = result.marked(out, took, second_read.unsettled(reads), unread)
        if pages.layout is not None:
            out = boxes.with_boxes(out, pages.layout)
        out["path"] = PATH_MODEL
        out["readingTier"] = tier
        out |= _ocr_warnings(tier)
        if reads:
            # A cell keeps its reads only when they disagreed (F7); the type was for the judge's prompt.
            out["reads"] = {
                p: {k: v for k, v in r.items() if k != "type"} for p, r in reads.items() if "[" not in p or r["doubts"]
            }
        _recorded(out, usage)
        out |= limited
        if proposal is not None:
            out["proposal"] = proposal
        if miss is not None:
            out["templateMiss"] = miss
        tokens = (usage.input_tokens, usage.output_tokens)
        fp = fingerprint_of(out, pages.layout) if not many and pages.layout is not None else None
        async with isolation.request_transaction():
            await self.store.finish(
                eid, status="done", outcome=outcome, result=out, at=self.clock(), tokens=tokens, fingerprint=fp
            )
            return await self._row(tenant, eid)

    async def _asks(
        self, row: ExtractionRow, system: str, user: str, schema: Json, *, many: bool, usage: Usage,
        shown: list[page_images.PageImage], as_job: bool = False, fields: list[FieldDefinition] | None = None,
    ) -> JsonValue:  # fmt: skip
        """The first reader's answer, in the shape asked for. One owner of every ask after the first: a reply that did
        not fit gets one re-ask in all (when only list rows were wrong it names just those rows, and the rows that were
        right are kept), and a reply that ended early (cut off, empty) is asked again as often as the
        team's extractRetries allows, with room for a longer reply when it was cut off. A declined or filtered reply is
        not asked again. Once any reply has ended early, a later failure of any kind ends the read (NoAnswer) instead of
        being raised, so the engine never runs the step again on top of these asks: one run makes at most 2 + retries
        asks. An outage before any reply ended early is raised as it was, for the engine's own retry."""
        assert self.models is not None
        first: ModelCallError | None = None
        retries, after, spent, asks = 0, DEFAULT_AFTER, 0, 0
        question, step, limit = user, second_read.FIRST, None
        reasked = False
        held: JsonValue = None  # the first answer that did not fit, and the rows of it the repair ask is about
        bad: dict[Place, list[int]] | None = None
        while True:
            asks += 1
            # `max_tokens` goes only on the ask after a cut-off reply, so a model client without it still reads.
            more: dict[str, int] = {} if limit is None else {"max_tokens": limit}
            try:
                answer = await self.models.structured(
                    system, question, schema, run=row.id, step=step, tenant=row.tenant_id, usage=usage, images=shown,
                    **more,
                )  # fmt: skip
                if many and answer == {}:
                    # The client turns text that is not JSON into {}; a read of several records has nothing to ask
                    # again about in it, so it counts as a reply that held no answer.
                    raise ModelCallError("the model's reply held no answer", code=EMPTY)
                if fields is not None:
                    # Two wrapping slips in list rows are undone before the schema judges the reply (prompt.mended).
                    answer = prompt.mended(fields, answer)
            except ModelCallError as e:
                if as_job and busy(e) is not None:
                    # A busy model fails nothing, even after a reply ended early: raised as it is, _refused makes the
                    # job wait the time asked and read again, where NoAnswer would end the read for a person to type.
                    raise
                if first is None:
                    if e.code not in ENDINGS:
                        raise
                    first = e
                    retries, after = await self._retry_rule(row)
                # A cut-off reply is asked again on a one-record read only: a longer list of records is the same cost
                # over, and an empty reply on either is worth one more ask at the same room.
                if e.code in RETRYABLE and spent < retries and (e.code == EMPTY or not many):
                    spent += 1
                    step = RETRY_STEP if spent == 1 else f"{RETRY_STEP}:{spent}"
                    limit = None if many else self._retry_limit()
                    continue
                raise NoAnswer(first, e, asks, after) from e
            if reasked and bad:
                # The repair ask held only the bad rows: the first answer's good rows and fields stay.
                answer = prompt.repaired(held, answer, bad)
            if errors := prompt.schema_errors(answer, schema):
                if reasked:
                    # The alias and the reply's start, so a reader sees which model sent what instead of the fields;
                    # masked as stored, since a reply can repeat a customer's details.
                    reply = mask(usage.reply) if usage.reply is not None else None
                    sent = [f"The model alias {usage.alias} replied: {reply}"] if reply is not None else []
                    raise UnfitReply([*errors, *sent], "The answer did not match the fields asked for.")
                reasked, held = True, answer
                # Only a one-record read repairs rows alone; a read of several records asks for the whole list again.
                bad = None if many else prompt.bad_rows(answer, schema)
                question, step = prompt.reask(user, errors, held, bad), REASK_STEP
                continue
            return answer

    async def _retry_rule(self, row: ExtractionRow) -> tuple[int, str]:
        if self.retry_policy is None:
            return DEFAULT_RETRIES, DEFAULT_AFTER
        return await self.retry_policy.rule(row.tenant_id, row.team)

    def _retry_limit(self) -> int:
        """The most tokens the ask after a cut-off reply may write: the deploy's retry limit, and always more than the
        first ask had."""
        first = (
            self.models.output_tokens
            if isinstance(self.models, ModelsService)
            else Settings.model_fields["extract_output_tokens"].default
        )
        return max(self.retry_output_tokens, first + 1)

    async def _unfinished(
        self, row: ExtractionRow, e: NoAnswer, fields: list[FieldDefinition], pages: Pages, *, many: bool,
        usage: Usage, tier: Json, limited: Json, who: Who, filled: Json, proposal: Json | None = None,
    ) -> ExtractionRow:  # fmt: skip
        """A read no model reply answered. Failed with the first ending's code when the team chose fail, and always for
        a read of several records, which has no record to draw. Otherwise it is done with outcome review: every field
        the form did not fill empty and each required one flagged, so a person types them in the review that already
        exists. It saves no tokens (a read that holds nothing would pull the test estimate down) and no
        `extraction.read` event (the file must not take a read of nulls as its data)."""
        if many or e.after == "fail":
            return await self._refused(row, e.first, usage)
        request = row.request
        try:
            floor = await self.floors.floor(row.tenant_id, row.team) if self.floors is not None else DEFAULT_FLOOR
        except FloorUnreadError as err:
            return await self._fail(row, "floor_unread", str(err), usage=usage)
        _, out = result.scored(
            fields, {}, pages.texts, pages.ocr, file_id=row.file_id, many=False, review_below=review_below(request),
            floor=floor,
        )  # fmt: skip
        # What the form filled stays on the read, so a person types only the fields the model could not answer.
        forms_map.merged(fields, out, filled)
        result.marked(out, set(), {})
        if e.last.code == DECLINED:
            log.info("extraction declined", extra={"extraction": row.id, **reply_logged(DECLINED, e.last.refusal)})
        out["reason"] = {
            "code": INCOMPLETE,
            "message": _unfinished_words(e, markdown.ocr_pages(tier.get("pages"))),
            "cause": e.last.code or "model_unavailable",
            "tries": e.tries,
        }
        out["readingTier"] = tier
        out |= _ocr_warnings(tier)
        _recorded(out, usage)
        out |= limited
        if proposal is not None:
            # The fields were the model's proposal, so the read keeps it as a read that was answered does.
            out["proposal"] = proposal
        async with isolation.request_transaction():
            await self.store.finish(row.id, status="done", outcome="review", result=out, at=self.clock())
            return await self._row(row.tenant_id, row.id)

    async def _markdown(
        self, row: ExtractionRow, file: FileInfo, pages: Pages, pictures: Pictures | None, usage: Usage, *,
        limited: bool,
    ) -> tuple[Pages, list[JsonValue], dict[int, str]]:  # fmt: skip
        """The pages as annotated Markdown (Readings.markdown), the only text the readers read, who read each page,
        and each page the vision model never transcribed that has no text to stand in, with how it ended. The layout
        stays the reading's, for boxes and templates."""
        if self.readings is None:
            return pages, markdown.readers(pages.texts, pages.ocr, vision=False), {}
        who = Who(tenant_id=row.tenant_id, team=row.team, actor=row.asked_by)
        seen = markdown.paged(file.mime) and pictures is not None and await pictures.allowed()
        settings = ocr_of(row.request.get("ocr"))
        made, missed = await self.readings.markdown(
            who, file, "accurate" if seen else "fast", settings=settings, pages=pages, pictures=pictures, run=row.id,
            usage=usage, limited=limited, alias=VISION_ALIAS,
        )  # fmt: skip
        texts = {n: t for n, t in made.items() if t.strip()}
        lost = {n: code for n, code in missed.items() if n not in texts}
        read_by = markdown.readers(made, pages.ocr, vision=seen, missed=missed)
        return replace(pages, texts=texts, ocr=set(), confidence={}), read_by, lost

    async def _second_opinion(
        self, row: ExtractionRow, file: FileInfo, fields: list[FieldDefinition], first: Json, pages: Pages, *,
        pictures: Pictures | None, usage: Usage,
    ) -> tuple[Json, dict[str, Json], set[str]]:  # fmt: skip
        """The second reader, then the judge for the leaves, cells and tables in doubt (ops_documents.second_read):
        the answer, each path's reads, and the paths the judge settled. A second reader or judge that cannot answer
        leaves the first read as it is."""
        assert self.models is not None
        tenant, eid = row.tenant_id, row.id
        schema = prompt.schema_for(fields, many=False)
        text = "\n\n".join(f"Page {n}:\n{t}" for n, t in sorted(pages.texts.items()))
        images = await pictures.whole(sorted(pages.texts)) if pictures is not None and markdown.paged(file.mime) else []
        user = prompt.user_prompt(fields, {} if images else pages.texts, many=False, instructions=told(row))
        system = prompt.SYSTEM + (" The document is given as page images." if images else markdown.READER_NOTE)
        try:
            second = prompt.mended(fields, await self.models.structured(
                system, user, schema, run=eid, step=second_read.SECOND, tenant=tenant, usage=usage, images=images
            ))  # fmt: skip
        except ModelCallError as e:
            log.info("second reader unavailable", extra={"extraction": eid, "code": e.code})
            return first, {}, set()
        if prompt.schema_errors(second, schema):
            return first, {}, set()
        # Reader 2 saw only the pages it was shown: a cell on another page is one reader's (F7).
        seen = {i.page for i in images} if images else None
        reads = second_read.compared(fields, first, an_object(second, "the second read"), text, seen=seen)
        doubted = second_read.doubted(fields, reads)
        if not doubted:
            return first, reads, set()
        asked = prompt.schema_for(doubted, many=False)
        try:
            judged = await self.models.structured(
                second_read.JUDGE_SYSTEM, second_read.judge_prompt(doubted, reads, text, told(row)), asked, run=eid,
                step=second_read.JUDGE, tenant=tenant, usage=usage, images=images,
            )  # fmt: skip
        except ModelCallError as e:
            log.info("judge unavailable", extra={"extraction": eid, "code": e.code})
            return first, reads, set()
        if not isinstance(judged, dict):
            log.info("judge answered no object", extra={"extraction": eid})
            return first, reads, set()
        # Only the fields asked are read from the judge's answer; one naming more is not refused for it.
        wanted = {f["key"] for f in doubted}
        said = cast(Json, prompt.mended(doubted, {k: v for k, v in cast(Json, judged).items() if k in wanted}))
        if prompt.schema_errors(said, asked):
            return first, reads, set()
        answer, took = second_read.settled(fields, first, said, reads)
        return answer, reads, took

    async def _by_form(
        self, row: ExtractionRow, fields: list[FieldDefinition], filled: Json, pages: Pages, pictures: Pictures | None,
        *, tier: Json, limited: Json,
    ) -> ExtractionRow:  # fmt: skip
        """The read of a fillable form whose typed values fill every field, with no model call. Its checks run as for
        any read: a field a check fails is asked again alone, which is the only call the read can make."""
        try:
            floor = await self.floors.floor(row.tenant_id, row.team) if self.floors is not None else DEFAULT_FLOOR
        except FloorUnreadError as err:
            return await self._fail(row, "floor_unread", str(err))
        _, out = result.scored(
            [], {}, pages.texts, pages.ocr, file_id=row.file_id, many=False, review_below=review_below(row.request),
            floor=floor,
        )  # fmt: skip
        forms_map.merged(fields, out, filled)
        usage = Usage()
        try:
            _, out = await self._ruled(row, out, pages, usage, floor, pictures=pictures)
        except CheckRejected as e:
            return await self._fail(row, "check_rejected", str(e), {"details": [e.check]}, usage=usage)
        outcome = result.marked(out, set(), {})
        if pages.layout is not None:
            out = boxes.with_boxes(out, pages.layout)
        out["path"] = PATH_FORM
        out["readingTier"] = tier
        out |= limited
        _recorded(out, usage)
        if usage.input_tokens or usage.output_tokens:
            # A field a check sent back to the model spent tokens; kept out of the columns the test estimate averages,
            # which price a whole model read.
            out["rereadTokens"] = {"input": usage.input_tokens, "output": usage.output_tokens}
        async with isolation.request_transaction():
            await self.store.finish(row.id, status="done", outcome=outcome, result=out, at=self.clock())
            return await self._row(row.tenant_id, row.id)

    async def _by_template(
        self,
        row: ExtractionRow,
        layouts: list[JsonValue],
        pages: Pages,
        pictures: Pictures | None,
        *,
        tier: Json,
        limited: Json,
        filled: Json,
    ) -> tuple[ExtractionRow | None, Json | None]:
        """The read from the first template the file matches, with no model call, or None and the best miss.
        A matched template whose required zone reads nothing is a miss too (likely the wrong form), so the model reads
        the file rather than a part being saved; a zone that reads an invalid value is re-read alone. The zones read
        only the fields the form did not fill; a value typed into the form is kept as it is."""
        assert pages.layout is not None
        every = fields_of(row.request)
        fields = [f for f in every if f["key"] not in filled]
        floor = await self.floors.floor(row.tenant_id, row.team) if self.floors is not None else DEFAULT_FLOOR
        best: templates.Miss | None = None
        for held in layouts:
            # Read when it is tried, so a template the file never reaches cannot fail the read.
            template = TEMPLATE(held)
            found = templates.match(template, pages.layout)
            if isinstance(found, templates.Miss):
                best = found if best is None or found.score > best.score else best
                continue
            outcome, out = result.scored(
                fields,
                templates.read(template, found, pages.layout),
                pages.texts,
                pages.ocr,
                file_id=row.file_id,
                many=False,
                review_below=review_below(row.request),
                floor=floor,
                word_confidence=pages.confidence,
            )
            empty = [
                f["key"]
                for f in fields
                if f.get("required")
                and an_object(an_object(out["fields"], "fields")[f["key"]], f["key"]).get("extractedValue") is None
            ]
            if empty:
                best = templates.Miss(found.template_id, 1.0, [f"zone {k} read nothing" for k in empty])
                continue
            if filled:
                forms_map.merged(every, out, filled)
            usage = Usage()
            try:
                outcome, out = await self._ruled(row, out, pages, usage, floor, pictures=pictures)
            except CheckRejected as e:
                return await self._fail(row, "check_rejected", str(e), {"details": [e.check]}, usage=usage), None
            out = boxes.with_boxes(out, pages.layout) | {"path": PATH_TEMPLATE, "templateId": found.template_id}
            out["readingTier"] = tier
            out |= _ocr_warnings(tier)
            out |= limited
            _recorded(out, usage)
            if usage.input_tokens or usage.output_tokens:
                # A field re-read by the model spent tokens; they are on the read, but kept out of the columns the test
                # estimate averages, which price a whole model read.
                out["rereadTokens"] = {"input": usage.input_tokens, "output": usage.output_tokens}
            # No tokens: a template read is left out of the measured cost an estimate prices model reads at.
            async with isolation.request_transaction():
                await self.store.finish(row.id, status="done", outcome=outcome, result=out, at=self.clock())
                return await self._row(row.tenant_id, row.id), None
        return None, best.wire() if best is not None else None

    async def _ruled(
        self,
        row: ExtractionRow,
        out: Json,
        pages: Pages,
        usage: Usage,
        floor: float,
        *,
        pictures: Pictures | None = None,
        took: set[str] | None = None,
    ) -> tuple[result.Status, Json]:
        """The read after its checks. A failing check whose `onFail` is reject ends the read (CheckRejected) before
        anything else runs. A failing check whose `onFail` is judge sends the lists and fields it names to
        the judge first (`_judged`), and the paths the judge settled join `took`. Then every field a rule rejected (its
        type, pattern, emptyWhen or a `sum` or `before` check) is asked again in one model call naming only those
        fields and why; a value that now passes every rule replaces the first, and one that still fails goes to review
        with the rule named. When the read may show page images, a field read below its review threshold joins the
        re-read too, and each field whose words were found goes with a crop of the page around them."""
        checks = [CHECK(c) for c in entries(row.request.get("checks"))]
        fields = an_object(out["fields"], "fields")
        failing = rules.failing(fields, checks)
        if rejected := [c for c in failing if rules.action(c) == rules.REJECT]:
            raise CheckRejected(str(rejected[0]["id"]))
        judge = [c for c in failing if rules.action(c) == rules.JUDGE]
        if judge and self.models is not None and self.second_opinion:
            settled = await self._judged(row, fields, judge, pages, usage, floor=floor, pictures=pictures)
            if took is not None:
                took |= settled
        first = copy.deepcopy(fields)
        rules.apply(first, checks)
        failures = rules.failed(first, checks)
        crops = await self._crops(row, first, failures, pages, floor=floor, pictures=pictures)
        failures |= {
            k: (an_object(first[k], f"field {k}").get("extractedValue"), LOW_CONFIDENCE)
            for k in crops
            if k not in failures
        }
        if failures and self.models is not None:
            asked = [f for f in fields_of(row.request) if f["key"] in failures]
            schema = prompt.schema_for(asked, many=False)
            try:
                answer = await self.models.structured(
                    prompt.SYSTEM, prompt.reread(
                        asked, pages.texts, failures, await self._examples(row, asked), instructions=told(row)
                    ),
                    schema,
                    run=row.id, step="extract:reread", tenant=row.tenant_id, usage=usage,
                    images=list(crops.values()),
                )  # fmt: skip
            except ModelCallError:
                answer = None
            # A re-read the model cannot answer keeps the first read's values and their rule failures; an answer
            # that is not an object fails the read.
            said: Json = {k: v for k, v in an_object(answer or {}, "the re-read's answer").items() if k in failures}
            if answer is not None and not prompt.schema_errors(said, schema):
                _, again = result.scored(
                    asked, said, pages.texts, pages.ocr, file_id=row.file_id, many=False,
                    review_below=review_below(row.request), floor=floor, word_confidence=pages.confidence,
                )  # fmt: skip
                for key, value in an_object(again["fields"], "fields").items():
                    r = an_object(value, f"field {key}")
                    if not r.get("rejected") and r.get("value") is not None:
                        fields[key] = {**r, "reread": True}
        rules.apply(fields, checks)
        out["needsReview"] = [*result.flagged(fields)]
        return ("review" if out["needsReview"] else "ok"), out

    async def _judged(
        self, row: ExtractionRow, fields: Json, failing: list[Check], pages: Pages, usage: Usage, *, floor: float,
        pictures: Pictures | None,
    ) -> set[str]:  # fmt: skip
        """The lists and fields the failing checks name, sent to the judge (the second read's one judge path) with the
        page images, each with why; what the judge answers replaces them in `fields`, scored as a read is. A judge
        that cannot answer, or answers nothing for a field, leaves the first read and its check failing. Returns the
        paths now the judge's."""
        assert self.models is not None
        why: dict[str, list[JsonValue]] = {}
        for check in failing:
            for key in rules.roots(check):
                why.setdefault(key, []).append(f"breaks the check {check['id']}")
        asked = [f for f in fields_of(row.request) if f["key"] in why]
        values = rules.plain(fields)
        reads: dict[str, Json] = {
            f["key"]: {
                "first": values.get(f["key"]),
                "second": None,
                "doubts": why[f["key"]],
                "type": shapes.kind_of(f),
            }
            for f in asked
        }
        text = "\n\n".join(f"Page {n}:\n{t}" for n, t in sorted(pages.texts.items()))
        paged = pictures is not None and markdown.paged(pictures.mime)
        images = await pictures.whole(sorted(pages.texts)) if pictures is not None and paged else []
        schema = prompt.schema_for(asked, many=False)
        try:
            judged = await self.models.structured(
                second_read.JUDGE_SYSTEM, second_read.judge_prompt(asked, reads, text, told(row)), schema, run=row.id,
                step=second_read.JUDGE, tenant=row.tenant_id, usage=usage, images=images,
            )  # fmt: skip
        except ModelCallError as e:
            log.info("judge unavailable for a failed check", extra={"extraction": row.id, "code": e.code})
            return set()
        if not isinstance(judged, dict):
            log.info("judge answered no object for a failed check", extra={"extraction": row.id})
            return set()
        said: Json = {k: v for k, v in cast(Json, judged).items() if k in why}
        given = [f for f in asked if f["key"] in said]
        if not given or prompt.schema_errors(said, prompt.schema_for(given, many=False)):
            return set()
        _, again = result.scored(
            given, said, pages.texts, pages.ocr, file_id=row.file_id, many=False,
            review_below=review_below(row.request), floor=floor, word_confidence=pages.confidence,
        )  # fmt: skip
        took: set[str] = set()
        for key, value in an_object(again["fields"], "fields").items():
            r = an_object(value, f"field {key}")
            if isinstance(r.get("rows"), list) and not r["rows"] and fields.get(key) is not None:
                continue  # a judge giving no rows keeps the first read's, and the check still fails
            fields[key] = r
            took |= {p for p, _ in result.walked({key: r})}
        return took

    async def _crops(
        self,
        row: ExtractionRow,
        fields: Json,
        failures: dict[str, tuple[JsonValue, str]],
        pages: Pages,
        *,
        floor: float,
        pictures: Pictures | None,
    ) -> dict[str, page_images.PageImage]:
        """The crops a re-read shows: each field that failed a rule or was read below its threshold, where its
        words were found on the page. A doubtful field with no words found adds nothing an image could show."""
        if pictures is None or pages.layout is None or self.models is None:
            return {}
        asked = {f["key"]: f for f in fields_of(row.request)}
        below = review_below(row.request)
        doubtful: list[str] = []
        for k, value in fields.items():
            r = an_object(value, f"field {k}")
            confidence = r.get("confidence")
            if k in failures:
                doubtful.append(k)
            elif r.get("value") is not None and confidence is not None and k in asked:
                if not isinstance(confidence, int | float | str):
                    raise Malformed(f"field {k}'s confidence {confidence!r} is not a number")
                if float(confidence) < threshold(asked[k], below, floor):
                    doubtful.append(k)
        boxed: dict[str, list[Box]] = {}
        for k in doubtful:
            r = an_object(fields[k], f"field {k}")
            citation = an_object(r.get("citation") or {}, f"field {k}'s citation")
            found = boxes.locate(pages.layout, citation.get("page"), citation.get("quote"), boxes.printed(r))
            if found and found["boxes"]:
                boxed[k] = found["boxes"]
        return await pictures.crops(boxed)

    def _pictures(
        self, row: ExtractionRow, file: FileInfo, layout: Layout | None, *, accurate: bool
    ) -> Pictures | None:
        """The read's page images when its document type version allows them, still under the team's policy,
        read on first use, and the alias, which models-service checks. Each page is turned by the turn its reading
        recorded (`layout`)."""
        if not accurate or self.page_image_policy is None:
            return None
        policy = self.page_image_policy
        who = Who(tenant_id=row.tenant_id, team=row.team, actor=row.asked_by)

        async def load() -> bytes:
            return await self.files.read(who, file)

        async def allow() -> bool:
            return await policy.allowed(row.tenant_id, row.team)

        turns = {p["number"]: p["turn"] for p in (layout or {"pages": []})["pages"] if "turn" in p}
        return Pictures(load, file.mime, allow, turns=turns, upright_timeout_s=self.upright_timeout_s)

    async def layout_of(self, who: Who, row: ExtractionRow) -> Layout:
        """The layout an extraction read: from the stored reading of its file's bytes, else read again from the file."""
        if self.readings is not None and row.file_digest:
            ocr = ocr_of(row.request.get("ocr"))
            stored = await self.readings.stored_of(row.team, row.file_digest, ocr)
            if stored is not None:
                return layout_of(stored)
        file = await self.files.readable(who, row.file_id)
        # The pages the extraction read: for an office or text file read as pages, its drawing's.
        readings = self.readings
        if readings is not None and readings.reads_as_pages(file) and await self._sees_pages(who, row.request):
            file = await readings.as_pages(who, file)
        return layout_of(await self._reading(who, file, row.request))

    async def _propose(self, row: ExtractionRow, pages: Pages, usage: Usage) -> Json:
        """Fields in the document type's shape and a suggested name, read from the first pages only, so an unknown
        document's cost is bounded; the read that follows uses every page like any other. A proposed field the scorer
        could not check (no key, an unknown type, a key twice) is left out."""
        assert self.models is not None
        size = row.request.get("proposePages") or PROPOSE_PAGES
        if not isinstance(size, int | float | str):
            raise Malformed(f"proposePages {size!r} is not a number")
        first = sorted(pages.texts)[: int(size)]
        user = prompt.propose_prompt([pages.texts[n] for n in first], hint=narrow.field(row.request, "hint", str))
        answer = await self.models.structured(
            prompt.PROPOSE_SYSTEM, user, prompt.PROPOSAL_SCHEMA, run=row.id, step="propose", tenant=row.tenant_id,
            usage=usage,
        )  # fmt: skip
        if errors := prompt.schema_errors(answer, prompt.PROPOSAL_SCHEMA):
            answer = await self.models.structured(
                prompt.PROPOSE_SYSTEM, prompt.reask(user, errors), prompt.PROPOSAL_SCHEMA, run=row.id,
                step="propose:reask", tenant=row.tenant_id, usage=usage,
            )  # fmt: skip
            if errors := prompt.schema_errors(answer, prompt.PROPOSAL_SCHEMA):
                raise UnfitReply(errors, "The proposed fields did not match the shape asked for.")
        raw = narrow.json_object(answer)
        kept: list[Json] = []
        for f in entries(raw.get("fields")):
            if not isinstance(f, dict):
                continue
            key, kind = f.get("key"), f.get("type") or "text"
            if not isinstance(key, str) or not key or kind not in FIELD_TYPES or any(k["key"] == key for k in kept):
                continue
            named: Json = {k: f[k] for k in ("key", "label", "description", "options") if k in f}
            kept.append(named | {"type": kind})
        return {"name": str(raw.get("name") or ""), "fields": [*kept]}

    async def _refused(
        self, row: ExtractionRow, e: ModelCallError, usage: Usage | None = None, *, as_job: bool = False
    ) -> ExtractionRow:
        if as_job and (wait := busy(e)) is not None:
            # A busy model failed nothing: the extraction is queued again and its job waits as a reading's does. A
            # read inside its request has no job to wait, so it fails with model_rate_limited as before.
            await self.store.requeue(row.id)
            raise wait from e
        # An answer the table has no words for says only that the model failed; its own text names the upstream.
        code, message = REFUSALS.get(e.code or "", ("model_unavailable", "The model could not answer. Try again."))
        log.info("extraction refused", extra={"extraction": row.id, **reply_logged(e.code, e, e.refusal)})
        return await self._fail(row, code, message, usage=usage)

    async def _unfit(self, row: ExtractionRow, e: UnfitReply, usage: Usage) -> ExtractionRow:
        """A reply that still does not fit the fields asked for: failed with the code and the fixed sentence. What the
        schema refused repeats what the file holds, so it is kept nowhere."""
        log.info("extraction reply unfit", extra={"extraction": row.id, **reply_logged(SCHEMA_ERROR, *e.errors)})
        return await self._fail(row, SCHEMA_ERROR, e.said, usage=usage)

    async def _fail(
        self, row: ExtractionRow, code: str, message: str, extra: Json | None = None, *, usage: Usage | None = None
    ) -> ExtractionRow:
        """Settle as failed: the error, and the tokens billed before it when there were any, saved and the row read
        back in one transaction."""
        tokens = (usage.input_tokens, usage.output_tokens) if usage is not None and usage.calls else None
        async with isolation.request_transaction():
            await self.store.finish(
                row.id, status="failed", at=self.clock(), error_code=code, error=message, result=extra, tokens=tokens
            )
            return await self._row(row.tenant_id, row.id)

    async def _row_of(self, answer: Json) -> ExtractionRow | None:
        """The row behind `answer`; none when the answer names no row, which is then shown as a read with no saved
        type is."""
        if not isinstance(eid := answer.get("id"), str):
            return None
        async with isolation.request_transaction():
            return await self.store.get(eid)

    async def _row(self, tenant: str, extraction_id: str) -> ExtractionRow:
        found = await self.store.get(extraction_id)
        assert found is not None
        return found


def _page_lost(ended: str) -> tuple[str, str]:
    """The read's error for a page the vision model never transcribed: its refusal as a read's, or the page limit."""
    if ended == PAST_LIMIT:
        return (
            ended,
            f"The vision model reads the first {MARKDOWN_PAGES} pages; read the file with OCR on for the rest.",
        )
    return REFUSALS.get(ended, ("model_unavailable", "The model could not answer. Try again."))


def _ocr_warnings(tier: Json) -> Json:
    """The result's `warnings`: one sentence per page OCR read, left out when no page was. Taken from the tier's page
    list: `_markdown` clears the OCR set of the pages it returns."""
    said = markdown.ocr_warnings(tier.get("pages"))
    return {"warnings": [*said]} if said else {}


def _unfinished_words(e: NoAnswer, ocr: list[int]) -> str:
    """What a person reads on a read that no reply answered, by how its first ask ended, and the pages OCR read, whose
    text may be why the model could not answer."""
    ask = {
        DECLINED: "The model declined to read this file.",
        FILTERED: "The provider's content filter stopped the model's reply.",
    }.get(e.first.code or "")
    if ask is None:
        again = ", even after trying again" if e.tries > 1 else ""
        ask = f"The model did not finish reading this file{again}."
    named = ", ".join(str(n) for n in ocr)
    where = f" Page {named} was read by OCR." if len(ocr) == 1 else f" Pages {named} were read by OCR." if ocr else ""
    return f"{ask}{where} Type the required fields yourself."


def _failure_of(cause: BaseException) -> tuple[str, str]:
    """The code and words a read stopped by `cause` is settled with: a page the file lacks says so, since a retry
    cannot get past it; any other stop is a failed read a retry may get past."""
    if isinstance(cause, PageOutOfRangeError):
        return "page_out_of_range", str(cause)
    return "failed", FAILED_WORDS


def _within_file(request: Json, pages: Pages) -> None:
    """Refuses a request for pages the file does not have, once the file has been opened and its pages counted."""
    past = sorted(n for n in _segment_pages(request) or () if n > pages.count)
    if past:
        named = f"Page {past[0]} is" if len(past) == 1 else f"Pages {', '.join(str(n) for n in past)} are"
        total = f"{pages.count} page{'' if pages.count == 1 else 's'}"
        raise PageOutOfRangeError(f"{named} not in the file, which has {total}.")


def _pages_of(reading: Reading) -> Pages:
    unread = frozenset(p.number for p in reading.pages if p.source == "none" and p.unread_code != NO_WORDS)
    return replace(page_text(layout_of(reading)), forms=tuple(reading.form_fields), unread=unread)


def _limited(pages: Pages, request: Json) -> tuple[Pages, Json]:
    """The pages a read may send: the pages the request names, the first `maxPages` of them, then as many as fit under
    `maxTokens` (ops_contracts.readings, which a workflow's Full text trims with too). `readPages` when a limit applied
    and `pagesRead` naming them when the request named pages, `partial` when the token ceiling left pages unread."""
    max_pages = _whole(request["maxPages"], "maxPages") if request.get("maxPages") else None
    max_tokens = _whole(request["maxTokens"], "maxTokens") if request.get("maxTokens") else None
    wanted = _segment_pages(request)
    texts = pages.texts if wanted is None else {n: t for n, t in pages.texts.items() if n in wanted}
    keep, said = readings_contract.within(list(texts.items()), max_pages, max_tokens)
    answer: Json = dict(said)
    if wanted is not None:
        # A segment's read is always limited: unlimited, the file's whole Markdown would be read in its place.
        answer |= {"readPages": len(keep), "pagesRead": list[JsonValue](keep)}
    if not answer:
        return pages, {}
    texts = {n: pages.texts[n] for n in keep}
    confidence = {n: c for n, c in pages.confidence.items() if n in texts}
    layout = pages.layout if wanted is None or pages.layout is None else _layout_within(pages.layout, wanted)
    # A form field on a page the read may not send never fills a field: a segment's read would take its neighbour's.
    forms = tuple(f for f in pages.forms if f.page in texts)
    # Of the pages nobody could read, those the read was to take: the segment's own, or up to where the limit fell.
    last = max(keep, default=0)
    unread = frozenset(n for n in pages.unread if (n <= last if wanted is None else n in wanted))
    limited = replace(
        pages, texts=texts, ocr={n for n in pages.ocr if n in texts}, confidence=confidence, layout=layout, forms=forms,
        unread=unread,
    )  # fmt: skip
    return limited, answer


def _layout_within(layout: shapes.Layout, wanted: set[int]) -> shapes.Layout:
    """The layout of a segment's pages only, numbered as in the file: a template matched against the whole file finds
    the packet's first document of its form, so a second document of that form would read the first one's values."""
    return {
        "engine": layout["engine"],
        "pages": [p for p in layout["pages"] if p["number"] in wanted],
        "blocks": [b for b in layout["blocks"] if b["page"] in wanted],
        "words": [w for w in layout["words"] if w["page"] in wanted],
    }


def _segment_pages(request: Json) -> set[int] | None:
    """The pages a split segment's read may see, or None for a read of the whole file."""
    asked = request.get("pages")
    return None if asked is None else {_whole(n, "pages") for n in a_list(asked, "pages")}


def default_extractor(files: Files, engine: Any, settings: Settings, *, readings: Readings | None = None) -> Extractor:
    """On models-service with this process's own model key (OPS_MODELS_KEY) and on platform-service for the floor.
    Without models-service every extraction fails `not_configured` rather than calling a provider; without
    platform-service the catalogue's default floor applies, as it does for the workflow worker."""
    models: Models | None = None
    if settings.models is not None and settings.models_key is not None:
        # Called with this service's model key, not a service token, so it is not a ServiceClient.
        http = httpx.AsyncClient(base_url=settings.models.base, timeout=settings.models.timeout_s)
        models = ModelsService(
            http, settings.models_key.get_secret_value(), output_tokens=settings.extract_output_tokens
        )
    floors: Floors | None = None
    pictures: PageImagePolicy | None = None
    tiers: ReadingTierPolicy | None = None
    masking: MaskingPolicy | None = None
    retries: RetryPolicy | None = None
    required_mode: RequiredPolicy | None = None
    if (endpoint := settings.platform) is not None:
        # One HTTP client for every team's ServiceClient below; each names its own tenant and team.
        platform = httpx.AsyncClient(base_url=endpoint.base, timeout=endpoint.timeout_s)

        def client(tenant: str, team: str) -> ServiceClient:
            return ServiceClient.for_settings(
                settings,
                platform,
                service="documents",
                audience="platform",
                scopes=["settings:view"],
                timeout=endpoint.timeout_s,
                tenant=lambda: tenant,
                team=lambda: team,
            )

        try:
            client("", "")
            floors = PlatformFloors(client)
            pictures = PlatformPageImages(client)
            tiers = pictures
            masking = PlatformMasking(client)
            retries = PlatformRetryRule(client)
            required_mode = PlatformRequiredMode(client)
        except ValueError as e:  # no service signing key outside dev
            log.warning("no service signing key; extractions cannot read the floor", extra={"error": str(e)})
    return Extractor(
        files, ExtractionsStore(engine), models, floors, readings=readings, page_image_policy=pictures,
        reading_tier_policy=tiers, masking=masking, upright_timeout_s=settings.documents_upright_timeout_s,
        retry_policy=retries, required_policy=required_mode, retry_output_tokens=settings.extract_retry_output_tokens,
    )  # fmt: skip
