"""Structured logs: one JSON object per line on stdout, for this code's records and every library's (spec 17 rule 6).

  configure_logging(service="kb-service")      # once, at start
  log = get_logger(__name__)
  log.info("knowledge.source.saved", source_id=sid)
  # {"ts":"…Z","level":"info","event":"knowledge.source.saved","logger":"ops_kb.store","service.name":"kb-service",
  #  "request_id":"req_…","tenant_id":"local","team_id":"team_ops","source_id":"src_…"}

structlog builds our records and hands them to the standard library; uvicorn's, httpx's and SQLAlchemy's records reach
the same formatter through its foreign_pre_chain, so both go through one chain: level and timestamp, the ids, the
active OpenTelemetry span, JSON. The ids come from context variables their owners keep (the request id in
`request_timing`, the tenant and team in `ops_store`): each owner registers a reader with `add_context`, so this module
imports nothing above it. An OTLP exporter can later attach to the same root logger.
"""

from __future__ import annotations

import io
import json
import logging as _logging
import re
import sys
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TextIO

import structlog
from structlog.stdlib import BoundLogger, ProcessorFormatter
from structlog.typing import EventDict, Processor, WrappedLogger

from ops_pii import mask, masked

# The fields every line starts with, in this order; the ids are null when nothing has set them.
SERVICE = "service.name"
IDS = ("request_id", "tenant_id", "team_id")
_FIRST = ("ts", "level", "event", "logger", SERVICE, *IDS, "trace_id", "span_id")
# The handler configure_logging owns on the root logger; a second call replaces it instead of adding another.
_HANDLER = "ops-json"
# Keys whose value is never printed: header and keyword spellings alike (X-Api-Key, api_key, apikey, a key ending
# -key or _key). Numbers stay (input_tokens is a count, not a token).
_SECRET_KEY = re.compile(r"token|secret|passw|authorization|api[-_]?key|[-_]key$|cookie", re.IGNORECASE)
REDACTED = "[redacted]"
# A query string (it can carry an API key): from `?` to the next space or quote, when it holds a `name=value`. Read
# per run of such characters (_drop_query): a pattern from each `?` scanning for a later `=` is quadratic in a run of
# many `?`.
_RUN = re.compile(r"[^\s\"'<>#]+")


def _drop_query(run: re.Match[str]) -> str:
    text = run.group()
    start = text.find("?")
    return text[:start] if start >= 0 and "=" in text[start + 1 :] else text


# A bearer token written into text: a message, a detail, an exception.
_BEARER = re.compile(r"(?i)\b(bearer)\s+[^\s\"',;]+")
# Fields this module writes: ids and names, never personal data, so they are not masked.
_UNMASKED = frozenset({"ts", "level", "logger", SERVICE, *IDS, "trace_id", "span_id"})


_service: dict[str, str | None] = {SERVICE: None}
# The service a context's lines name when several services share one process (name_service); unset, the process's.
_named: ContextVar[str | None] = ContextVar("ops_log_service", default=None)
_sources: list[Callable[[], Mapping[str, str | None]]] = []

try:
    from opentelemetry import trace as _otel_trace
except ImportError:  # pragma: no cover - opentelemetry-api is optional; without it no line carries a trace id
    _otel_trace = None


def add_context(source: Callable[[], Mapping[str, str | None]]) -> Callable[[], None]:
    """Registers a reader of ids held in context variables (`request_id`, `tenant_id`, `team_id`). Each line asks every
    reader; a value the call names itself, or an earlier reader found, is kept. Returns what unregisters it."""
    if source not in _sources:
        _sources.append(source)
    return lambda: _sources.remove(source) if source in _sources else None


def _add_service(_: WrappedLogger, __: str, event: EventDict) -> EventDict:
    event.setdefault(SERVICE, _named.get() or _service[SERVICE])
    return event


def _flatten_extra(_: WrappedLogger, __: str, event: EventDict) -> EventDict:
    """`log.warning("x", extra={...})`, the standard library's form, gives the same top-level fields as keywords."""
    # uvicorn's ANSI-coloured copy of its message, for its own console formatter.
    event.pop("color_message", None)
    extra = event.get("extra")
    if isinstance(extra, Mapping):
        del event["extra"]
        for key, value in extra.items():  # pyright: ignore[reportUnknownVariableType]
            event.setdefault(str(key), value)  # pyright: ignore[reportUnknownArgumentType]
    return event


def _add_ids(_: WrappedLogger, __: str, event: EventDict) -> EventDict:
    for key in IDS:
        event.setdefault(key, None)
    for source in _sources:
        for key, value in source().items():
            if value is not None and event.get(key) is None:
                event[key] = value
    return event


def _add_trace(_: WrappedLogger, __: str, event: EventDict) -> EventDict:
    if _otel_trace is None:
        return event
    span = _otel_trace.get_current_span().get_span_context()
    if span.is_valid:
        event.setdefault("trace_id", format(span.trace_id, "032x"))
        event.setdefault("span_id", format(span.span_id, "016x"))
    return event


def _text(value: str) -> str:
    return mask(_BEARER.sub(rf"\1 {REDACTED}", _RUN.sub(_drop_query, value)))


def _scrub(value: Any, key: str | None = None) -> Any:
    """`value`, logged under `key`, masked by `ops_pii.masked`: a field named as personal data (ssnLast4, account_id)
    whole, a number included; a secret's field redacted; every text's query strings dropped and bearer tokens hidden."""
    return masked(value, key, text=_text, hidden=lambda k, v: REDACTED if _secret(k, v) else None)


def _secret(key: str, value: Any) -> bool:
    return bool(_SECRET_KEY.search(key)) and not isinstance(value, bool | int | float) and value is not None


def redact(_: WrappedLogger, __: str, event: EventDict) -> EventDict:
    """Drops the value of any secret-named key, strips query strings and masks personal data (`ops_pii.mask`) in every
    other string, nested values included. It runs last before rendering, so nothing a later step adds escapes it."""
    for key, value in list(event.items()):
        if key in _UNMASKED:
            continue
        event[key] = REDACTED if _secret(key, value) else _scrub(value, key)
    return event


def _render(_: WrappedLogger, __: str, event: EventDict) -> str:
    ordered = {k: event.pop(k) for k in _FIRST if k in event}
    return json.dumps({**ordered, **event}, default=str, separators=(",", ":"))


# Shared by our records (before they leave structlog) and every other library's (inside the formatter).
_CHAIN: list[Processor] = [
    structlog.stdlib.add_log_level,
    structlog.processors.TimeStamper(fmt="iso", utc=True, key="ts"),
    structlog.stdlib.add_logger_name,
    _add_service,
    _flatten_extra,
    _add_ids,
    _add_trace,
    structlog.processors.format_exc_info,
    redact,
]

structlog.configure(
    processors=[structlog.stdlib.filter_by_level, *_CHAIN, ProcessorFormatter.wrap_for_formatter],
    logger_factory=structlog.stdlib.LoggerFactory(),
    wrapper_class=BoundLogger,
    cache_logger_on_first_use=True,
)


def json_formatter() -> ProcessorFormatter:
    """The formatter configure_logging puts on stdout; a test wraps a stream in it to read exactly what a line says."""
    return ProcessorFormatter(
        foreign_pre_chain=[structlog.stdlib.ExtraAdder(), *_CHAIN],
        processors=[ProcessorFormatter.remove_processors_meta, _render],
    )


def get_logger(name: str) -> BoundLogger:
    """`log.debug|info|warning|error|exception(event, **fields)`: `event` is a literal dotted name, never a sentence
    with values in it. Warning means a person should act; something worth noting is info."""
    return structlog.stdlib.get_logger(name)


def quiet_request_logs() -> None:
    """httpx and httpcore log every request's URL at INFO, and LiteLLM's router logs a provider's error text at INFO,
    which a 401 or 403 body can fill with the key. Redaction strips query strings from what reaches stdout; this keeps
    the volume down and keeps the raw URL and that text out of handlers that do not render through `json_formatter`
    (a test's captured records)."""
    for name in ("httpx", "httpcore", "LiteLLM", "LiteLLM Router", "LiteLLM Proxy"):
        _logging.getLogger(name).setLevel(_logging.WARNING)


def silence_opentelemetry_logs() -> None:
    """The OpenTelemetry packages log through the standard library with an error's text (a refused connection names
    the address, a full queue is one line per span). `telemetry` logs what a person needs, so theirs print nothing."""
    library = _logging.getLogger("opentelemetry")
    library.propagate = False
    # Without a handler of its own, a logger that does not propagate prints warnings to stderr as plain text.
    library.addHandler(_logging.NullHandler())


def name_service(service: str) -> None:
    """For the current context, every line carries this service's name in place of the process's: this code's lines
    and every library's, in each task and thread started from the context."""
    _named.set(service)


def configure_logging(service: str, *, level: int = _logging.INFO, stream: TextIO | None = None) -> None:
    """Once at start: every record in the process, as JSON lines on stdout (`stream` for a test). Run uvicorn with
    `log_config=None` so its loggers reach this handler instead of their own, and `access_log=False`: each request's
    line is `http.request` (`request_timing`), which names the route template, never the raw path and query."""
    _service[SERVICE] = service
    handler = _logging.StreamHandler(stream or sys.stdout)
    handler.set_name(_HANDLER)
    handler.setFormatter(json_formatter())
    root = _logging.getLogger()
    for old in [h for h in root.handlers if h.get_name() == _HANDLER]:
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(level)
    _logging.captureWarnings(True)
    quiet_request_logs()


@contextmanager
def captured_logging(service: str) -> Generator[io.StringIO]:
    """For a test that reads log lines: every record as a JSON line in the stream, then the root logger as it was."""
    stream = io.StringIO()
    root = _logging.getLogger()
    level = root.level
    configure_logging(service=service, stream=stream)
    try:
        yield stream
    finally:
        root.setLevel(level)
        for handler in [h for h in root.handlers if getattr(h, "stream", None) is stream]:
            root.removeHandler(handler)
