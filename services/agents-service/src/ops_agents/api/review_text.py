"""A paused step's calls in words a reviewer reads: the question the step asks, what each option does, and
the values each call would send, without tool names, raw keys or raw floats. A tool's reviewer card template
(catalog `approval`) words it when there is one; any other operation is worded from its input schema's titles. The
same functions word every workflow's review, so nothing here knows one use case."""

from __future__ import annotations

import re
from collections.abc import Mapping
from contextvars import ContextVar
from decimal import Decimal
from typing import Any, TypedDict, cast

from ops_agents.activities.tools import EMPTY, card_rows, card_words, digits, fill, input_name
from ops_identity import ServiceCallError, ServiceUnreachable
from ops_pii import field_kind, names_an_id
from ops_service_kit.errors import ApiError
from ops_service_kit.http import Json, JsonValue
from ops_service_kit.narrow import json_object

from .deps import Runtime

# What the dev seed and tools-service's seed record as who asked for a review; a person reads it as Setup.
SEEDED_REQUESTERS = frozenset({"seed", "the tools-service seed"})


def requester(raw: str) -> str:
    """Who asked for a review as a person reads it: a seeded request is Setup, anyone else as recorded."""
    return "Setup" if raw in SEEDED_REQUESTERS else raw


_FILE_ID = re.compile(r"^fil_[A-Za-z0-9]+$")
# A value that reads as an id (mod_core_banking, apr_f150a1a6, wfrun_…): a row of a card, as a choice can look like one
# (release_funds), and never part of its sentence.
_MACHINE_ID = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$")


def humanize(key: str) -> str:
    """place_hold to "Place hold", accountId to "Account id"."""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", key).replace("_", " ").replace("-", " ").split()
    return " ".join(words).capitalize()


# A whole number this long may be an account's under any name; masking finds it only while its digits stand together.
LONG_NUMBER = 8


def currency_of(given: JsonValue) -> str | None:
    """The currency (an ISO code such as EUR) in what a call is `given`: its input of that name, when it is text."""
    for key, value in json_object(given).items():
        if input_name(key).endswith("currency") and isinstance(value, str) and value.strip():
            return value.strip().upper()
    return None


def shown(value: Any, *, money: bool, currency: str | None, key: str = "", fact: bool = False) -> str:
    """A value as a person reads it: a number with all its digits, grouped and without a trailing .0, money with its
    currency and two decimals when that loses nothing, yes or no for booleans, lists joined. The digits of a number
    whose name (`key`) says it is an id are never grouped: it is read whole, and masking finds it only then. Nor are
    those of a whole number of `LONG_NUMBER` digits, unless it is a `fact` a workflow's author wrote for the reader."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        text = digits(value) if isinstance(value, float) else str(value)
        if money:
            cents = len(text.partition(".")[2]) <= 2
            return format(Decimal(text), ",.2f" if cents else ",f") + (f" {currency}" if currency else "")
        long = not fact and "." not in text and len(text.lstrip("-")) >= LONG_NUMBER
        return text if long or names_an_id(key) or field_kind(key) else format(Decimal(text), ",f")
    if isinstance(value, list):
        return ", ".join(shown(v, money=money, currency=currency, key=key, fact=fact) for v in cast(list[Any], value))
    if isinstance(value, dict):
        return ", ".join(
            f"{humanize(str(k)).lower()} {shown(v, money=False, currency=None, key=str(k), fact=fact)}"
            for k, v in cast(Json, value).items()
        )
    return "" if value is None else str(value)


def _said(value: Any, key: str, *, money: bool = False, currency: str | None = None) -> str:
    """A value as a card's row says it: an empty one is sent too, so it is named."""
    return text if (text := shown(value, money=money, currency=currency, key=key)).strip() else EMPTY


def _object(value: Any) -> bool:
    """A record, or a list that holds one: expand into rows, never flatten into the sentence."""
    return isinstance(value, dict) or (
        isinstance(value, list) and any(isinstance(v, dict) for v in cast(list[Any], value))
    )


def object_rows(label: str, value: Any, key: str) -> list[dict[str, str]]:
    """An object the call sends as rows a person reads: one row per field, named "Fields · Status", so an
    approver sees each value the call would change rather than a raw object, or nothing at all. A list of objects is
    one group of rows per item. Nested records recurse the same way, so chat and the run page share this expander. A
    value sent empty is a row that says so. `key` is the name `value` is sent under."""
    if isinstance(value, list) and value:
        rows: list[dict[str, str]] = []
        for i, item in enumerate(cast(list[Any], value), start=1):
            rows += object_rows(f"{label} · {i}", item, key)
        return rows
    if isinstance(value, Mapping) and value:
        rows = []
        for k, v in cast(Json, value).items():
            name = f"{label} · {humanize(str(k))}"
            if _object(v):
                rows += object_rows(name, v, str(k))
            else:
                rows.append({"label": name, "value": _said(v, str(k))})
        return rows
    return [{"label": label, "value": _said(value, key)}]


def input_rows(args: Mapping[str, object]) -> list[dict[str, str]]:
    """Every input the call will send, as rows: a scalar as a person reads it, a record or list of records as one
    row per field. Chat approval cards and the run page both read a call this way."""
    rows: list[dict[str, str]] = []
    for k, v in args.items():
        if _object(v):
            rows += object_rows(humanize(str(k)), v, str(k))
        else:
            rows.append({"label": humanize(str(k)), "value": _said(v, str(k))})
    return rows


class CallWords(TypedDict):
    """A call in words (describe_call): the action short, the action with its values, what approving it does, what
    running it does whatever the choice is named, and its values as rows."""

    label: str
    sentence: str
    consequence: str | None
    does: str
    fields: list[dict[str, str]]


# Each operation the tool directory lists, by name: its input schema and description.
# Each operation's input schema, description and title (a plugin tool's; None for others).
Operations = dict[str, tuple[Json, str, str | None]]
_UNREAD: Any = object()


# The directory as this request already read it, keyed by the runtime; None outside a request (a worker, a test that
# calls a describer directly), where every call reads it.
_READ: ContextVar[dict[int, Operations | None] | None] = ContextVar("tool_directory_read", default=None)


class OneDirectoryRead:
    """ASGI middleware: a request reads the tool directory at most once, its streamed body included, however many
    calls its page or stream words (Human Tasks lists, chat widgets, Activity). Plain ASGI rather than
    BaseHTTPMiddleware, whose streamed body runs after the request's context has closed."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        token = _READ.set({})
        try:
            await self.app(scope, receive, send)
        finally:
            _READ.reset(token)


async def operations(rt: Runtime) -> Operations | None:
    """The tool directory's operations, read at most once per request (OneDirectoryRead) for every call it words;
    None when it cannot be read: a call is then worded from the catalog or its own keys."""
    seen = _READ.get()
    if seen is not None and id(rt) in seen:
        return seen[id(rt)]
    try:
        found: Operations | None = {
            # A directory that predates titles (or a test's stand-in) has none.
            op.name: (dict(op.input_schema or {}), str(op.description or ""), getattr(op, "title", None))
            for op in await rt.directory().operations()
        }
    except (ServiceCallError, ServiceUnreachable, ApiError):
        found = None
    if seen is not None:
        seen[id(rt)] = found
    return found


def _operation(rt: Runtime, tool: str, ops: Operations | None) -> tuple[Json, str]:
    """The operation's input schema and description from the tool directory, or the catalog's; empty when neither
    knows the tool. With the registry down the catalog's schema, or the call's own keys, word it instead of failing."""
    if ops and tool in ops:
        return ops[tool][:2]
    d = rt.catalog.tool(tool)
    return (dict(d.input_schema), d.description) if d else ({}, "")


async def tool_titles(rt: Runtime) -> dict[str, str]:
    """Each titled operation's title (a plugin tool's) for a chat card's wording; none while the directory
    cannot be read, so a card then reads by the operation's name rather than failing the reply."""
    ops = await operations(rt)
    return {name: title for name, (_, _, title) in (ops or {}).items() if title}


def call_label(catalog: Any, call: Mapping[str, object], titles: Mapping[str, str] | None = None) -> str:
    """The call's action in words, short ("Hold 2,140.55 on CHQ-2219", "Look up accounts"): the catalogue's approval
    action filled from the call, else the operation's name made readable. Needs no directory read, so a chat widget
    words its call as describe_call's `label` does."""
    tool = str(call.get("tool") or "")
    args = cast(Json, call.get("input") or {})
    if words := card_words((d := catalog.tool(tool)) and d.approval, args):
        return fill(words.action, {k: shown(v, money=False, currency=None, key=k) for k, v in args.items()})
    if titles and tool in titles:
        return titles[tool]
    return humanize(tool) if tool else "Run the step"


async def describe_calls(rt: Runtime, calls: Mapping[str, Mapping[str, JsonValue]]) -> dict[str, CallWords]:
    """Each call in words (describe_call), keyed as given, with the tool directory read once for all of them."""
    ops = await operations(rt) if calls else None
    return {k: await describe_call(rt, c, currency=None, money_key=None, ops=ops) for k, c in calls.items()}


async def describe_call(
    rt: Runtime, call: Mapping[str, JsonValue], *, currency: str | None, money_key: str | None, ops: Any = _UNREAD
) -> CallWords:
    """One call in words: `label` (the action, short), `sentence` (the action with its values), `consequence`, and
    `fields` [{label, value}]. `money_key` is the input the review reads as its amount (typed_fields), shown with the
    account's currency. `ops` is the directory already read (describe_calls); unread, it is read for this call."""
    tool = str(call.get("tool") or "")
    args = cast(Json, call.get("input") or {})
    ops_now = cast(Operations | None, await operations(rt) if ops is _UNREAD else ops)
    schema, description = _operation(rt, tool, ops_now)
    props = cast(Json, schema.get("properties") or {})
    titles = {input_name(k): str(p.get("title") or humanize(k)) for k, p in props.items() if isinstance(p, dict)}
    money = {k for k in args if money_key is not None and input_name(k) == input_name(money_key)}
    values: Json = {k: shown(v, money=k in money, currency=currency, key=k) for k, v in args.items()}

    def named_by(key: str) -> str:
        return titles.get(input_name(key), humanize(key))

    # The operation's own description says what running it does; its first sentence is enough.
    said = description.strip().split(". ")[0].rstrip(".")
    if words := card_words((d := rt.catalog.tool(tool)) and d.approval, args):
        return {
            "label": fill(words.action, values),
            "sentence": fill(words.title, values),
            # A card without a consequence line says what approving does by its operation's description.
            "consequence": words.consequence or (f"{said}." if said else None),
            "does": f"{said}." if said else fill(words.title, values),
            "fields": [{"label": label, "value": value} for label, value in card_rows(words, values, named_by)],
        }
    # Every input is a row, as the approver decides on what is sent. The sentence leaves out what no person reads in it:
    # an empty value, an id, and an object (a webhook's payload, a record's changed fields).
    fields = [
        {
            "label": named_by(k),
            "value": _said(v, k, money=k in money, currency=currency),
        }
        for k, v in args.items()
        if not _object(v)
    ]
    told = [f for f in fields if f["value"] != EMPTY and not _MACHINE_ID.match(f["value"])]
    named = ops_now[tool][2] if ops_now and tool in ops_now else None
    label = named or (humanize(tool) if tool else "Run the step")
    sentence = f"{label}: " + ", ".join(f"{f['label'].lower()} {f['value']}" for f in told) if told else label
    for k, v in args.items():
        if _object(v):
            fields += object_rows(named_by(k), v, k)
    return {
        "label": label,
        "sentence": sentence,
        "consequence": f"{said}." if said else None,
        "does": f"{said}." if said else sentence,
        "fields": fields,
    }


def under_choice(name: str, said: CallWords) -> str:
    """What stands under the choice `name` that sends the call `said` words. A tool's card says what approving does,
    which no other choice's line may say."""
    return (said["consequence"] or said["sentence"]) if name == "approve" else said["does"]


def question(*, options: list[str], first: Mapping[str, object] | None, customer: str, title: str) -> str:
    """The one question a step asks: which option, for whom, when it offers options; otherwise whether to run its
    call; otherwise the step's own title."""
    if len(options) > 1:
        words = [options[0], *(o[:1].lower() + o[1:] for o in options[1:])]
        choice = f"{', '.join(words[:-1])} or {words[-1]}"
        # Who it is about when the step names a customer; otherwise what it is, from the step's title.
        return f"{choice} for {customer}?" if customer else f"{title}: {choice[:1].lower()}{choice[1:]}?"
    if first is not None:
        return f"{first['sentence']}?"
    return title


def source_file(*values: Any) -> str | None:
    """The first file id in what the run was given or the step shows, breadth first: the document the decision is
    about, whatever key the workflow gave it."""
    queue = list(values)
    for _ in range(500):
        if not queue:
            return None
        v = queue.pop(0)
        if isinstance(v, str) and _FILE_ID.match(v):
            return v
        if isinstance(v, dict):
            queue.extend(cast(Json, v).values())
        elif isinstance(v, list):
            queue.extend(cast(list[Any], v))
    return None
