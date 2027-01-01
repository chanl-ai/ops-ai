"""Spans to a collector an installation names (OPS_TELEMETRY_ENDPOINT), and nothing a person or a model wrote.

With the setting unset, `exporting` makes the process's tracer provider one that records nothing, and opens no
connection. With it set, every span the process writes through the OpenTelemetry API (the agent loop's model, tool and
cycle steps) is rebuilt before it leaves: a new span holds only what `_Exporter._outgoing` copies, so a field a library
adds later does not leave until it is named here.

What leaves: the span's ids, its parent's id, its kind, its start and end, its status code, its operation
(`OPERATIONS`, or "span"), and each attribute named in `ATTRIBUTES` whose value is a number, a boolean or text that
reads as an id (`_ID`); a name in `WORDS` carries one of its words only. The resource holds the service's name and the
SDK's name, language and version.

What never leaves: any other attribute, a value that is a list or other text, events (messages, tool input and output,
exceptions), links, the status description, the trace state, the tracer's name, version, attributes and schema URL.

The client that posts is handed in (`Collector`, built by `ops_identity.collector_client`): this package makes no HTTP
call of its own. A batch is posted once.

The environment is read by `Settings` alone. The OpenTelemetry SDK reads `OTEL_*` variables for every argument left
unset, so each one is passed here."""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Sequence
from typing import Any, Protocol, TypedDict

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.metrics import NoOpMeterProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanLimits, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.sdk.version import __version__ as sdk_version
from opentelemetry.trace import NoOpTracerProvider, SpanContext, Status

from .logging import get_logger, silence_opentelemetry_logs
from .settings import Settings, StartRefused

log = get_logger(__name__)

TRACES_PATH = "/v1/traces"
CONTENT_TYPE = "application/x-protobuf"
# The first word of a span's name when it is one of these; the agent loop writes the tool's or the agent's name after
# it ("execute_tool lookup"), and that name is whatever a plugin or a person called it.
OPERATIONS = frozenset({"chat", "execute_tool", "invoke_agent", "execute_event_loop_cycle"})
OTHER_OPERATION = "span"
# Exact names. A name that is not here does not leave, whatever it starts with.
ATTRIBUTES = frozenset(
    {
        "gen_ai.operation.name",
        "gen_ai.request.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "gen_ai.usage.total_tokens",
        "gen_ai.usage.prompt_tokens",
        "gen_ai.usage.completion_tokens",
        "gen_ai.usage.cache_read_input_tokens",
        "gen_ai.usage.cache_write_input_tokens",
        "gen_ai.usage.cache_read.input_tokens",
        "gen_ai.usage.cache_creation.input_tokens",
        "gen_ai.server.time_to_first_token",
        "gen_ai.server.request.duration",
        "gen_ai.tool.name",
        "gen_ai.tool.status",
        "event_loop.cycle_id",
        "event_loop.parent_cycle_id",
    }
)
# Text that reads as an id: a model alias, a tool's name. A sentence has a space and fails; a longer value
# is dropped whole, because a cut one would read as another id.
_ID = re.compile(r"[A-Za-z0-9._:/-]{1,64}", re.ASCII)
# A name whose value is one of a few words, and leaves as one of them only.
WORDS = {"gen_ai.tool.status": frozenset({"success", "error"})}

# The SDK's own defaults, passed so that no OTEL_BSP_* variable sets them.
QUEUE_SPANS = 2048
BATCH_SPANS = 512
BATCH_EVERY_MS = 5000
# Events and links are never read, so the SDK keeps none. An attribute value past the id length is dropped on the way
# out; the SDK cuts at this length first so a span never holds a whole document in memory, and a cut value is still
# longer than an id.
LIMITS = SpanLimits(
    max_events=0,
    max_links=0,
    max_attributes=128,
    max_span_attributes=128,
    max_event_attributes=0,
    max_link_attributes=0,
    max_attribute_length=256,
    max_span_attribute_length=256,
)


def _operation(name: str) -> str:
    first = name.split(" ", 1)[0]
    return first if first in OPERATIONS else OTHER_OPERATION


def _may_leave(name: str, value: Any) -> bool:
    if name not in ATTRIBUTES:
        return False
    if name in WORDS:
        return isinstance(value, str) and value in WORDS[name]
    if isinstance(value, bool | int | float):
        return True
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _flush_nothing(left_s: float) -> None:
    pass


class Collector(Protocol):
    """The client the spans leave through. `post` sends the bytes once to `path` under the collector's address and
    answers the status; it raises when no status arrives. Called from the thread that batches the spans."""

    def post(self, path: str, body: bytes, content_type: str) -> int: ...

    def close(self) -> None: ...


class _Failure(TypedDict, total=False):
    """Why a post failed, as its log line says it: the collector's status, or the type of the error raised."""

    status: int
    error: str


class _Exporter(SpanExporter):
    def __init__(self, collector: Collector, resource: Resource) -> None:
        self._collector = collector
        self._resource = resource
        self._lock = threading.Lock()
        self._failing = False
        self._lost = 0
        self._stopped = False
        # Spans queued that no post has ended for, sent or failed. One the queue dropped because it was full stays
        # counted: it did not leave.
        self._waiting = 0

    def _outgoing(self, span: ReadableSpan, context: SpanContext) -> ReadableSpan:
        parent = span.parent
        return ReadableSpan(
            name=_operation(span.name),
            context=SpanContext(context.trace_id, context.span_id, is_remote=False, trace_flags=context.trace_flags),
            parent=None if parent is None else SpanContext(parent.trace_id, parent.span_id, is_remote=parent.is_remote),
            resource=self._resource,
            attributes={k: v for k, v in (span.attributes or {}).items() if _may_leave(k, v)},
            kind=span.kind,
            status=Status(span.status.status_code),
            start_time=span.start_time,
            end_time=span.end_time,
        )

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        # Nothing is raised from here: the SDK logs what an exporter raises, with the error's text.
        failure: _Failure | None = None
        try:
            outgoing = [self._outgoing(s, c) for s in spans if (c := s.get_span_context()) is not None]
            body = encode_spans(outgoing).SerializeToString()
            # One attempt: a failed batch is not sent again, its spans are lost and counted.
            status = self._collector.post(TRACES_PATH, body, CONTENT_TYPE)
            if not 200 <= status < 300:
                failure = {"status": status}
        except Exception as e:
            failure = {"error": type(e).__name__}
        self._note(failure, len(spans))
        return SpanExportResult.SUCCESS if failure is None else SpanExportResult.FAILURE

    def _note(self, failure: _Failure | None, spans: int) -> None:
        """One warning when the collector starts failing and one line when it answers again, never one per batch."""
        with self._lock:
            self._waiting -= spans
            if self._stopped:
                return
            if failure is not None:
                self._lost += spans
                if not self._failing:
                    self._failing = True
                    log.warning("telemetry_export_failing", **failure)
            elif self._failing:
                log.info("telemetry_export_recovered", spans_lost=self._lost)
                self._failing, self._lost = False, 0

    def queued(self) -> None:
        with self._lock:
            self._waiting += 1

    def waiting(self) -> int:
        with self._lock:
            return self._waiting

    def stop_noting(self) -> None:
        """After this, a post still in flight ends without a log line: the stop has already said it gave up."""
        with self._lock:
            self._stopped = True

    def shutdown(self) -> None:
        self._collector.close()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


class _Batches(BatchSpanProcessor):
    """Tells the exporter of each span it queues, so a stop knows whether any still waits for its post."""

    def __init__(self, exporter: _Exporter, meters: NoOpMeterProvider, post_wait_s: float) -> None:
        super().__init__(
            exporter,
            max_queue_size=QUEUE_SPANS,
            schedule_delay_millis=BATCH_EVERY_MS,
            max_export_batch_size=BATCH_SPANS,
            export_timeout_millis=post_wait_s * 1000,
            meter_provider=meters,
        )
        self._posting = exporter

    def on_end(self, span: ReadableSpan) -> None:
        # The library queues a span under this same condition.
        if span.context and span.context.trace_flags.sampled:
            self._posting.queued()
        super().on_end(span)


class _Provider(TracerProvider):
    def __init__(self, resource: Resource) -> None:
        # A meter provider is passed because the SDK otherwise asks the API for the process's one, and the API loads
        # the one OTEL_PYTHON_METER_PROVIDER names.
        self._meters = NoOpMeterProvider()
        super().__init__(
            sampler=ALWAYS_ON,
            resource=resource,
            shutdown_on_exit=False,
            span_limits=LIMITS,
            meter_provider=self._meters,
        )
        # The SDK reads OTEL_SDK_DISABLED here and takes no argument for it. The setting that turns telemetry on or
        # off is OPS_TELEMETRY_ENDPOINT, so the variable changes nothing.
        self._disabled = False

    def post_through(self, exporter: _Exporter, post_wait_s: float) -> None:
        """Starts the thread that batches the spans; until then the provider keeps none."""
        self.add_span_processor(_Batches(exporter, self._meters, post_wait_s))


def exporting(
    service: str, settings: Settings, collector: Callable[[Settings], Collector] | None
) -> Callable[[float], None]:
    """From here the process's spans go to `settings.telemetry_endpoint`; with none set, no span is recorded. Answers
    the flush a stopping process calls with the seconds its stop has left: the spans still queued get that long to
    leave. `collector` builds the client they are posted with; an address with none given refuses the start.

    The OpenTelemetry API takes one tracer provider per process and keeps the first. When another is in place, by a
    library that set it before the start, its spans are not this module's: one warning says so, nothing is posted and
    no thread is started."""
    silence_opentelemetry_logs()
    if settings.telemetry_endpoint is None:
        # Set, and not left to the API: with none set the API loads the provider OTEL_PYTHON_TRACER_PROVIDER names.
        trace.set_tracer_provider(NoOpTracerProvider())
        if not isinstance(trace.get_tracer_provider(), NoOpTracerProvider):
            log.warning("telemetry_provider_not_ours", posting=False)
        return _flush_nothing
    if collector is None:
        raise StartRefused(
            "OPS_TELEMETRY_ENDPOINT is set and this start was given no client to post with: pass "
            "ops_identity.collector_client as Service.collector"
        )
    # Built here and not with Resource.create, which runs the detectors OTEL_EXPERIMENTAL_RESOURCE_DETECTORS names
    # (host, process, user) and merges OTEL_RESOURCE_ATTRIBUTES and OTEL_SERVICE_NAME.
    resource = Resource(
        {
            "service.name": service,
            "telemetry.sdk.name": "opentelemetry",
            "telemetry.sdk.language": "python",
            "telemetry.sdk.version": sdk_version,
        }
    )
    exporter = _Exporter(collector(settings), resource)
    provider = _Provider(resource)
    trace.set_tracer_provider(provider)
    if trace.get_tracer_provider() is not provider:
        exporter.shutdown()
        log.warning("telemetry_provider_not_ours", posting=True)
        return _flush_nothing
    provider.post_through(exporter, settings.telemetry_post_timeout_s)

    def flush(left_s: float) -> None:
        # The SDK's flush has no time limit of its own (it blocks on the post), so it runs beside the wait.
        flushed = threading.Event()

        def leave() -> None:
            provider.shutdown()
            flushed.set()

        threading.Thread(target=leave, name="telemetry-flush", daemon=True).start()
        # With no span waiting there is nothing the stop gave up, however little time it had.
        if not flushed.wait(left_s) and exporter.waiting():
            exporter.stop_noting()
            log.warning("telemetry_flush_gave_up", waited_s=round(left_s, 2))

    return flush
