"""Real models for the layout-first pipeline's measured run (`make docs-baseline PIPELINE=layout BUDGET=n`): a language
model that maps word ids to fields, and a vision model that reads one flagged region from a crop of its page. Both call
models-service through ops_service_kit's ModelCalls on the extract alias, so every call is metered and logged like the
current pipeline's.

The key has no cap of its own, so `Meter` is the run's only stop: before each call it adds that call's worst case to
what the call log says the run has spent, and refuses the call when the sum could pass the budget. A refused or
unreadable reply raises `Failed`, so the run scores that document as failed rather than as fields the model missed."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar, cast

import pdfplumber
from PIL import Image

from ops_documents.layout.words import Page, Region
from ops_extract.page_images import IMAGE_MIMES, MAX_SIDE, RESOLUTION, PageImage
from ops_service_kit.model_calls import ModelCallError, ModelCalls, Usage

Json = dict[str, Any]
T = TypeVar("T")
# The most one call may write: the current pipeline's cap, so the two runs' worst cases are priced alike.
OUTPUT_CAP = 8000
# An image's input tokens at the most (a crop is drawn at most MAX_SIDE on its longest side).
IMAGE_TOKENS = 2000
PROMPT_TOKENS = 600
# The margin around a region, in fractions of the page, so the model sees the chart's axes and legend edge.
MARGIN = 0.02

LANGUAGE_SYSTEM = (
    "You map fields to the words of a document. Each word has an id, a page, its text and its box on the page "
    "[x0, y0, x1, y1] in points from the top left; a word marked struck was struck through, one marked hand was "
    "handwritten. For each field, answer the ids of the words that make up its value, in reading order, and nothing "
    "else. Answer an empty list when the document does not hold the field. Never answer an id that is not listed."
)
CHART_SYSTEM = (
    "You read one chart from an image. Answer its columns (the category or year labels along the axis, in order) and "
    "each data series: its name exactly as the legend prints it, the legend colour it was read from (one of the "
    "listed colours, when the legend has colours), and its values in column order as printed or read off the chart."
)
STRUCK_SYSTEM = (
    "You see a part of a page and the words printed there, each with an id. Answer the ids of the words that are "
    "struck through by a line, and no others."
)
HAND_SYSTEM = (
    "You read the handwriting in an image of part of a page. Answer the handwritten text as written, and your "
    "confidence from 0 to 1 that it is read right."
)


class Stopped(Exception):
    """A call was not sent: with it, the run could pass its budget."""


class Failed(Exception):
    """The model refused the call or answered something unreadable."""


class Meter:
    """The run's spend: `spent()` reads the call log since the run began; `room(worst)` refuses a call whose worst case
    could take the spend past the budget. `calls` counts the calls this script sent, for the provenance check."""

    def __init__(self, spent: Callable[[], float], budget: float, price: tuple[float, float]) -> None:
        self.spent, self.budget, self.price = spent, budget, price
        self.calls = 0

    def worst(self, tokens_in: int) -> float:
        return (tokens_in * self.price[0] + OUTPUT_CAP * self.price[1]) / 1_000_000

    def room(self, tokens_in: int, what: str) -> None:
        so_far, worst = self.spent(), self.worst(tokens_in)
        if so_far + worst > self.budget:
            raise Stopped(f"stopped before {what}: ${so_far:.4f} spent, its worst case ${worst:.4f} could pass "
                          f"the ${self.budget:g} budget")  # fmt: skip


class Caller:
    """One event loop and one ModelCalls for the whole run, so the pipeline's synchronous protocols can call it."""

    def __init__(self, calls: ModelCalls, meter: Meter, tenant: str, loop: asyncio.AbstractEventLoop) -> None:
        self.calls, self.meter, self.tenant, self.loop = calls, meter, tenant, loop
        self.usage = Usage()

    def ask(self, step: str, system: str, user: str, schema: Json, *, parts: list[Json], what: str) -> Json:
        tokens_in = PROMPT_TOKENS + len(system) // 4 + len(user) // 4 + IMAGE_TOKENS * len(parts)
        self.meter.room(tokens_in, what)
        self.meter.calls += 1
        try:
            got = self._run(self.calls.structured(system, user, schema, tenant=self.tenant, step=step, parts=parts,
                                                  usage=self.usage, max_tokens=OUTPUT_CAP))  # fmt: skip
        except ModelCallError as e:
            raise Failed(f"{what}: {e.code or 'refused'}") from e
        if not isinstance(got, dict) or not got:
            raise Failed(f"{what}: the model's answer was empty or unreadable")
        return cast(Json, got)

    def _run(self, coro: Coroutine[Any, Any, T]) -> T:
        return self.loop.run_until_complete(coro)


def _word_line(w: Json) -> str:
    marks = ("struck " if w["struck"] else "") + ("hand " if w["handwritten"] else "")
    box = ",".join(str(round(v)) for v in w["box"])
    return f"{w['id']}\tp{w['page']}\t[{box}]\t{marks}{w['text']}"


class RealLanguage:
    def __init__(self, caller: Caller, name: str) -> None:
        self.caller, self.name = caller, name

    def map(self, definitions: list[Json], words: list[Json]) -> dict[str, list[str]]:
        fields = [{k: d[k] for k in ("field", "label", "type", "description") if d.get(k)} for d in definitions]
        user = ("Fields:\n" + json.dumps(fields, ensure_ascii=False) + "\n\nWords (id, page, box, marks and text):\n"
                + "\n".join(_word_line(w) for w in words))  # fmt: skip
        ids = {"type": "array", "items": {"type": "string"}}
        schema = {"type": "object", "properties": {d["field"]: ids for d in definitions},
                  "required": [d["field"] for d in definitions], "additionalProperties": False}  # fmt: skip
        got = self.caller.ask("layout-map", LANGUAGE_SYSTEM, user, schema, parts=[], what=f"{self.name} fields")
        return {k: [str(i) for i in cast(list[Any], v)] for k, v in got.items() if isinstance(v, list)}


def crop(data: bytes, mime: str, page: Page, region: Region) -> PageImage | None:
    """The region cut out of its page in colour (a chart's series are told apart by colour), with a small margin;
    None for a file with no drawable page (a Word file) or a page whose size the reader did not give."""
    if not page.width or not page.height:
        return None
    if mime in IMAGE_MIMES:
        image = Image.open(io.BytesIO(data)).convert("RGB")
    elif mime == "application/pdf":
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if not 1 <= page.number <= len(pdf.pages):
                return None
            image = pdf.pages[page.number - 1].to_image(resolution=RESOLUTION).original.convert("RGB")
    else:
        return None
    w, h = image.size
    b = region.box
    x0, x1 = max(0.0, b.x0 / page.width - MARGIN), min(1.0, b.x1 / page.width + MARGIN)
    y0, y1 = max(0.0, b.y0 / page.height - MARGIN), min(1.0, b.y1 / page.height + MARGIN)
    part = image.crop((round(x0 * w), round(y0 * h), round(x1 * w), round(y1 * h)))
    if max(part.size) > MAX_SIDE:
        part.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    part.save(buf, format="PNG", optimize=True)
    return PageImage(page.number, buf.getvalue())


def _inside(box: Any, region: Region) -> bool:
    cx, cy = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2
    return region.box.x0 <= cx <= region.box.x1 and region.box.y0 <= cy <= region.box.y1


class RealVision:
    """Reads each flagged region from its crop. `crops` keeps every crop sent, so a person can check them by eye."""

    def __init__(self, caller: Caller, name: str, data: bytes, mime: str) -> None:
        self.caller, self.name, self.data, self.mime = caller, name, data, mime
        self.crops: dict[str, bytes] = {}

    def look(self, region: Region, page: Page) -> Json:
        image = crop(self.data, self.mime, page, region)
        if image is None:
            return {}
        self.crops[f"{self.name}-{region.id}"] = image.png
        what = f"{self.name} {region.kind} {region.id}"
        if region.kind == "struck":
            words = [w for w in page.words if _inside(w.box, region)]
            user = "Words:\n" + "\n".join(f"{w.id}\t{w.text}" for w in words)
            schema = {"type": "object", "properties": {"struck": {"type": "array", "items": {"type": "string"}}},
                      "required": ["struck"], "additionalProperties": False}  # fmt: skip
            return self.caller.ask("layout-look", STRUCK_SYSTEM, user, schema, parts=[image.part()], what=what)
        if region.kind == "handwriting":
            schema = {"type": "object", "properties": {"text": {"type": "string"}, "confidence": {"type": "number"}},
                      "required": ["text", "confidence"], "additionalProperties": False}  # fmt: skip
            return self.caller.ask(
                "layout-look", HAND_SYSTEM, "Read the handwriting.", schema, parts=[image.part()], what=what
            )
        legend = sorted({w.colour for w in page.words if w.colour})
        user = "Legend colours: " + (", ".join(legend) if legend else "none printed")
        series = {"type": "object", "properties": {
            "name": {"type": "string"}, "colour": {"type": "string"},
            "values": {"type": "array", "items": {"type": "string"}}}, "required": ["name", "values"]}  # fmt: skip
        schema = {"type": "object", "properties": {"columns": {"type": "array", "items": {"type": "string"}},
                  "series": {"type": "array", "items": series}}, "required": ["columns", "series"]}  # fmt: skip
        return self.caller.ask("layout-look", CHART_SYSTEM, user, schema, parts=[image.part()], what=what)
