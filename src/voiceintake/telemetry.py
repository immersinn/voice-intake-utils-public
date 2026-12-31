# SPDX-License-Identifier: AGPL-3.0-or-later
"""OpenTelemetry setup (design D6, D18): providers, OTLP/HTTP export with a local JSONL fallback, JSON logging."""

import json
import logging
import os
import re
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterator, MutableMapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from opentelemetry import _logs as otel_logs
from opentelemetry import metrics as otel_metrics
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler, ReadableLogRecord
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor, LogRecordExporter, LogRecordExportResult
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    Histogram,
    MetricExporter,
    MetricExportResult,
    MetricsData,
    PeriodicExportingMetricReader,
    Sum,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.trace import Span, StatusCode

from voiceintake.config import Settings, get_settings

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine
    from starlette.types import ASGIApp, Receive, Scope, Send

SERVICE_API = "vi-api"
SERVICE_WORKER = "vi-worker"
SERVICE_CLI = "vi-cli"

ATTR_RECORDING_ID = "vi.recording_id"
ATTR_TRANSCRIPT_ID = "vi.transcript_id"
ATTR_JOB_ID = "vi.job_id"
ATTR_CLASSIFIER_VERSION = "vi.classifier_version"
ATTR_ERROR_CODE = "vi.error_code"
ATTR_STT_MODEL = "stt.model"
ATTR_STT_AUDIO_SECONDS = "stt.audio_seconds"
ATTR_TRANSCRIPT_REPLACED_VERSION = "vi.transcript.replaced_version"  # int; only on a job that superseded a transcript
ATTR_LLM_MODEL = "llm.model"

# Health checks poll every few seconds; tracing them buried the pipeline spans and rotated them out of logs/otel
# (ADR-0011).
UNTRACED_PATHS = "/api/health$"
_UNTRACED = re.compile(UNTRACED_PATHS)


def untraced_request(scope: MutableMapping[str, Any]) -> bool:
    """FastAPI's built-in telemetry `exclude` hook: True for a request whose path matches UNTRACED_PATHS."""
    return _UNTRACED.search(str(scope.get("path", ""))) is not None


class UntracedRequests:
    """ASGI middleware: no instrumentation at all inside a request excluded by UNTRACED_PATHS.

    The request spans are skipped by FastAPI's `exclude` hook; this also keeps the request's SQL queries from turning
    into parentless root spans, whatever the handler runs.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and untraced_request(scope):
            with untraced():
                await self.app(scope, receive, send)
            return
        await self.app(scope, receive, send)


_log = logging.getLogger("voiceintake.telemetry")


def _iso(ns: int | None) -> str | None:
    if ns is None:
        return None
    return datetime.fromtimestamp(ns / 1e9, tz=UTC).isoformat()


def _hex(value: int, width: int) -> str | None:
    return format(value, f"0{width}x") if value else None


def _attrs(attributes: Any) -> dict[str, Any]:
    return dict(attributes) if attributes else {}


def _resource(resource: Resource) -> dict[str, Any]:
    return dict(resource.attributes)


# --------------------------------------------------------------------------- JSONL sink and exporters


class JsonlSink:
    """Append-only JSONL file shared by the span, metric and log exporters of one process."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def write(self, rows: Sequence[dict[str, Any]]) -> bool:
        if not rows:
            return True
        text = "".join(json.dumps(row, default=str) + "\n" for row in rows)
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(text)
            except OSError:
                return False
        return True


def span_to_dict(span: ReadableSpan) -> dict[str, Any]:
    ctx = span.get_span_context()
    assert ctx is not None  # noqa: S101 -- finished spans always carry a context
    status = span.status
    return {
        "kind": "span",
        "name": span.name,
        "trace_id": _hex(ctx.trace_id, 32),
        "span_id": _hex(ctx.span_id, 16),
        "parent_span_id": _hex(span.parent.span_id, 16) if span.parent else None,
        "start_time": _iso(span.start_time),
        "end_time": _iso(span.end_time),
        "attributes": _attrs(span.attributes),
        "status": {"code": status.status_code.name, "description": status.description},
        "events": [
            {"name": ev.name, "time": _iso(ev.timestamp), "attributes": _attrs(ev.attributes)} for ev in span.events
        ],
        "resource": _resource(span.resource),
    }


def metrics_to_rows(data: MetricsData) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for rm in data.resource_metrics:
        res = _resource(rm.resource)
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                for point in metric.data.data_points:
                    row: dict[str, Any] = {
                        "kind": "metric",
                        "name": metric.name,
                        "unit": metric.unit,
                        "attributes": _attrs(point.attributes),
                        "time": _iso(point.time_unix_nano),
                        "resource": res,
                    }
                    if isinstance(metric.data, Histogram):
                        row["type"] = "histogram"
                        row.update(count=point.count, sum=point.sum, min=point.min, max=point.max)  # pyright: ignore[reportAttributeAccessIssue]
                        row.update(bucket_counts=list(point.bucket_counts), explicit_bounds=list(point.explicit_bounds))  # pyright: ignore[reportAttributeAccessIssue]
                    else:
                        row["type"] = "sum" if isinstance(metric.data, Sum) else "gauge"
                        row["value"] = point.value  # pyright: ignore[reportAttributeAccessIssue]
                    rows.append(row)
    return rows


def log_to_dict(record: ReadableLogRecord) -> dict[str, Any]:
    lr = record.log_record
    return {
        "kind": "log",
        "time": _iso(lr.timestamp or lr.observed_timestamp),
        "level": lr.severity_text,
        "msg": lr.body,
        "trace_id": _hex(lr.trace_id or 0, 32),
        "span_id": _hex(lr.span_id or 0, 16),
        "attributes": _attrs(lr.attributes),
        "resource": _resource(record.resource),
    }


class JsonlSpanExporter(SpanExporter):
    def __init__(self, sink: JsonlSink) -> None:
        self.sink = sink

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        ok = self.sink.write([span_to_dict(s) for s in spans])
        return SpanExportResult.SUCCESS if ok else SpanExportResult.FAILURE

    def shutdown(self) -> None:
        return None


class JsonlMetricExporter(MetricExporter):
    def __init__(self, sink: JsonlSink) -> None:
        super().__init__()
        self.sink = sink

    def export(self, metrics_data: MetricsData, timeout_millis: float = 10_000, **kwargs: Any) -> MetricExportResult:
        ok = self.sink.write(metrics_to_rows(metrics_data))
        return MetricExportResult.SUCCESS if ok else MetricExportResult.FAILURE

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        return None


class JsonlLogExporter(LogRecordExporter):
    def __init__(self, sink: JsonlSink) -> None:
        self.sink = sink

    def export(self, batch: Sequence[ReadableLogRecord]) -> LogRecordExportResult:
        ok = self.sink.write([log_to_dict(r) for r in batch])
        return LogRecordExportResult.SUCCESS if ok else LogRecordExportResult.FAILURE

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True


# --------------------------------------------------------------------------- OTLP with fallback


class FallbackDecision:
    """Process-wide switch shared by the three signal exporters.

    A failed OTLP export flips it: every batch of every signal goes to the local JSONL file until `retry_after_s` have
    passed, then the next export tries OTLP again (a collector that was still starting or restarted is picked up again).
    A successful export clears the switch.
    """

    def __init__(self, retry_after_s: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self.retry_after_s = retry_after_s
        self._tripped_at: float | None = None

    @property
    def fallen_back(self) -> bool:
        with self._lock:
            if self._tripped_at is None:
                return False
            return self._clock() - self._tripped_at < self.retry_after_s

    def trip(self, signal: str) -> None:
        with self._lock:
            first = self._tripped_at is None
            self._tripped_at = self._clock()
        if first:
            _log.warning(
                "OTLP export of %s failed; falling back to local JSONL, retrying OTLP in %.0f s",
                signal,
                self.retry_after_s,
            )

    def recover(self) -> None:
        with self._lock:
            was_tripped = self._tripped_at is not None
            self._tripped_at = None
        if was_tripped:
            _log.info("OTLP export recovered; local JSONL fallback ended")


class FallbackSpanExporter(SpanExporter):
    def __init__(self, primary: SpanExporter, local: SpanExporter, decision: FallbackDecision) -> None:
        self.primary, self.local, self.decision = primary, local, decision

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        if not self.decision.fallen_back:
            try:
                if self.primary.export(spans) == SpanExportResult.SUCCESS:
                    self.decision.recover()
                    return SpanExportResult.SUCCESS
            except Exception:  # noqa: BLE001 -- any transport failure triggers the fallback
                _log.debug("OTLP export raised", exc_info=True)
            self.decision.trip("traces")
        return self.local.export(spans)

    def shutdown(self) -> None:
        self.primary.shutdown()
        self.local.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True


class FallbackMetricExporter(MetricExporter):
    def __init__(self, primary: MetricExporter, local: MetricExporter, decision: FallbackDecision) -> None:
        super().__init__()
        self.primary, self.local, self.decision = primary, local, decision

    def export(self, metrics_data: MetricsData, timeout_millis: float = 10_000, **kwargs: Any) -> MetricExportResult:
        if not self.decision.fallen_back:
            try:
                if self.primary.export(metrics_data, timeout_millis=timeout_millis) == MetricExportResult.SUCCESS:
                    self.decision.recover()
                    return MetricExportResult.SUCCESS
            except Exception:  # noqa: BLE001 -- any transport failure triggers the fallback
                _log.debug("OTLP export raised", exc_info=True)
            self.decision.trip("metrics")
        return self.local.export(metrics_data, timeout_millis=timeout_millis)

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        self.primary.shutdown(timeout_millis=timeout_millis)
        self.local.shutdown(timeout_millis=timeout_millis)


class FallbackLogExporter(LogRecordExporter):
    def __init__(self, primary: LogRecordExporter, local: LogRecordExporter, decision: FallbackDecision) -> None:
        self.primary, self.local, self.decision = primary, local, decision

    def export(self, batch: Sequence[ReadableLogRecord]) -> LogRecordExportResult:
        if not self.decision.fallen_back:
            try:
                if self.primary.export(batch) == LogRecordExportResult.SUCCESS:
                    self.decision.recover()
                    return LogRecordExportResult.SUCCESS
            except Exception:  # noqa: BLE001 -- any transport failure triggers the fallback
                _log.debug("OTLP export raised", exc_info=True)
            self.decision.trip("logs")
        return self.local.export(batch)

    def shutdown(self) -> None:
        self.primary.shutdown()
        self.local.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True


# --------------------------------------------------------------------------- JSON logging


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ts, level, logger, msg and, inside a span, trace_id and span_id."""

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        ctx = trace.get_current_span().get_span_context()
        if ctx.is_valid:
            out["trace_id"] = format(ctx.trace_id, "032x")
            out["span_id"] = format(ctx.span_id, "016x")
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


# --------------------------------------------------------------------------- state and init


@dataclass
class _State:
    service_name: str = ""
    tracer_provider: TracerProvider | None = None
    meter_provider: MeterProvider | None = None
    logger_provider: LoggerProvider | None = None
    handlers: list[logging.Handler] = field(default_factory=list[logging.Handler])
    decision: FallbackDecision = field(default_factory=FallbackDecision)
    jsonl_path: Path | None = None
    engines: weakref.WeakSet[Engine] = field(default_factory=weakref.WeakSet)
    httpx_done: bool = False
    langchain_done: bool = False


_state = _State()
_lock = threading.RLock()


def is_initialized() -> bool:
    return _state.tracer_provider is not None


def jsonl_path() -> Path | None:
    """The per-process JSONL fallback file of the current init (it exists only once something was written)."""
    return _state.jsonl_path


def fell_back_to_jsonl() -> bool:
    return _state.decision.fallen_back


def init_telemetry(
    service_name: str,
    settings: Settings | None = None,
    *,
    export_interval_s: float = 10.0,
    otlp_timeout_s: float = 5.0,
) -> None:
    """Create tracer, meter and logger providers once per process; later calls are no-ops until shutdown."""
    with _lock:
        if is_initialized():
            return
        settings = settings or get_settings()
        pid = os.getpid()
        resource = Resource.create({"service.name": service_name, "service.instance.id": str(pid)})
        path = Path(settings.LOGS_DIR) / "otel" / f"{service_name}-{pid}.jsonl"
        sink = JsonlSink(path)
        decision = FallbackDecision()
        span_exp: SpanExporter = JsonlSpanExporter(sink)
        metric_exp: MetricExporter = JsonlMetricExporter(sink)
        log_exp: LogRecordExporter = JsonlLogExporter(sink)
        endpoint = settings.OTEL_EXPORTER_OTLP_ENDPOINT.strip().rstrip("/")
        if endpoint:
            span_exp = FallbackSpanExporter(
                OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces", timeout=otlp_timeout_s), span_exp, decision
            )
            metric_exp = FallbackMetricExporter(
                OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics", timeout=otlp_timeout_s), metric_exp, decision
            )
            log_exp = FallbackLogExporter(
                OTLPLogExporter(endpoint=f"{endpoint}/v1/logs", timeout=otlp_timeout_s), log_exp, decision
            )

        tracer_provider = TracerProvider(resource=resource, shutdown_on_exit=False)
        tracer_provider.add_span_processor(BatchSpanProcessor(span_exp))
        reader = PeriodicExportingMetricReader(
            metric_exp, export_interval_millis=export_interval_s * 1000, export_timeout_millis=otlp_timeout_s * 1000
        )
        meter_provider = MeterProvider(metric_readers=[reader], resource=resource, shutdown_on_exit=False)
        logger_provider = LoggerProvider(resource=resource, shutdown_on_exit=False)
        logger_provider.add_log_record_processor(BatchLogRecordProcessor(log_exp))

        # Globals can be set once per process; instrumentation we wrap gets the providers explicitly.
        if not isinstance(trace.get_tracer_provider(), TracerProvider):
            trace.set_tracer_provider(tracer_provider)
        if not isinstance(otel_metrics.get_meter_provider(), MeterProvider):
            otel_metrics.set_meter_provider(meter_provider)
        if not isinstance(otel_logs.get_logger_provider(), LoggerProvider):
            otel_logs.set_logger_provider(logger_provider)

        stdout_handler = logging.StreamHandler(sys.stdout)
        stdout_handler.setFormatter(JsonFormatter())
        otel_handler = LoggingHandler(level=logging.NOTSET, logger_provider=logger_provider)
        root = logging.getLogger()
        if root.level == logging.NOTSET or root.level > logging.INFO:
            root.setLevel(logging.INFO)
        for handler in (stdout_handler, otel_handler):
            root.addHandler(handler)

        _state.service_name = service_name
        _state.tracer_provider = tracer_provider
        _state.meter_provider = meter_provider
        _state.logger_provider = logger_provider
        _state.handlers = [stdout_handler, otel_handler]
        _state.decision = decision
        _state.jsonl_path = path


def shutdown_telemetry() -> None:
    """Flush and shut down the providers and remove the logging handlers. A later init starts afresh."""
    with _lock:
        if not is_initialized():
            return
        root = logging.getLogger()
        for handler in _state.handlers:
            root.removeHandler(handler)
        for provider in (_state.tracer_provider, _state.meter_provider, _state.logger_provider):
            if provider is not None:
                provider.force_flush()
                provider.shutdown()
        _state.tracer_provider = _state.meter_provider = _state.logger_provider = None
        _state.handlers = []


def _unwrap_langchain() -> None:
    """`LangchainInstrumentor.uninstrument` names some targets as a module plus "Class.method", which `unwrap` cannot
    resolve, so those wrappers stay behind, bound to the old tracer, and shadow the next `instrument` call."""
    from langchain_core.callbacks import BaseCallbackManager
    from langgraph.pregel import Pregel
    from langgraph.types import Command
    from opentelemetry.instrumentation.utils import unwrap

    for owner, attr in (
        (BaseCallbackManager, "__init__"),
        (Pregel, "stream"),
        (Pregel, "astream"),
        (Command, "__init__"),
    ):
        unwrap(owner, attr)


def reset_telemetry_for_tests() -> None:
    """Shut down, remove instrumentation and clear every bit of module state."""
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.langchain import LangchainInstrumentor
    from opentelemetry.instrumentation.sqlalchemy.engine import EngineTracer

    with _lock:
        shutdown_telemetry()
        if _state.httpx_done:
            HTTPXClientInstrumentor().uninstrument()
        if _state.langchain_done:
            LangchainInstrumentor().uninstrument()
            _unwrap_langchain()
        if _state.engines:
            EngineTracer.remove_all_event_listeners()
        _state.engines = weakref.WeakSet()
        _state.httpx_done = False
        _state.langchain_done = False
        _state.decision = FallbackDecision()
        _state.jsonl_path = None
        _state.service_name = ""


# --------------------------------------------------------------------------- helpers


def get_tracer(name: str) -> trace.Tracer:
    provider = _state.tracer_provider
    return provider.get_tracer(name) if provider else trace.get_tracer(name)


def get_meter(name: str) -> otel_metrics.Meter:
    provider = _state.meter_provider
    return provider.get_meter(name) if provider else otel_metrics.get_meter(name)


def current_trace_id() -> str | None:
    """32-hex trace ID of the current span, or None outside a span."""
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


def record_error(span: Span, error_code: str, exc: BaseException | None = None) -> None:
    span.set_attribute(ATTR_ERROR_CODE, error_code)
    span.set_status(StatusCode.ERROR, str(exc) if exc is not None else error_code)
    if exc is not None:
        span.record_exception(exc)


@contextmanager
def untraced() -> Iterator[None]:
    """Suppress instrumentation (SQL spans, HTTP client spans) inside the block."""
    from opentelemetry.instrumentation.utils import suppress_instrumentation

    with suppress_instrumentation():
        yield


def instrument_sqlalchemy(engine: Engine) -> None:
    """Trace one engine. Uses EngineTracer directly: `SQLAlchemyInstrumentor` refuses SQLAlchemy 2.1 and imports the
    asyncio extension (needs greenlet, which this project does not install)."""
    from opentelemetry.instrumentation.sqlalchemy.engine import EngineTracer
    from opentelemetry.semconv.metrics import MetricInstruments

    with _lock:
        if engine in _state.engines:
            return
        usage = get_meter("voiceintake.sqlalchemy").create_up_down_counter(
            MetricInstruments.DB_CLIENT_CONNECTIONS_USAGE, unit="connections"
        )
        EngineTracer(get_tracer("voiceintake.sqlalchemy"), engine, usage)
        _state.engines.add(engine)


def instrument_httpx() -> None:
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    with _lock:
        if _state.httpx_done:
            return
        HTTPXClientInstrumentor().instrument(
            tracer_provider=_state.tracer_provider, meter_provider=_state.meter_provider
        )
        _state.httpx_done = True


def instrument_langchain() -> None:
    """Trace LangChain and LangGraph runs (OpenLLMetry): a span per graph, node and model call, with token usage.

    Prompt and completion content stays out of the telemetry. OpenLLMetry puts the inputs and outputs of every chain
    and model call (the transcript excerpt among them) into span attributes unless `TRACELOOP_TRACE_CONTENT` is
    `false`; it reads the variable on every call, so setting it here, whatever the environment held, switches content
    capture off for the life of the process. The Anthropic SDK's own `anthropic.messages.create` spans are pinned to
    metadata only the same way (`ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE`; read when a client is built, so call
    this before the chat model is created).
    """
    from opentelemetry.instrumentation.langchain import LangchainInstrumentor

    with _lock:
        if _state.langchain_done:
            return
        os.environ["TRACELOOP_TRACE_CONTENT"] = "false"
        os.environ["ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE"] = "metadata_only"
        LangchainInstrumentor().instrument(tracer_provider=_state.tracer_provider, meter_provider=_state.meter_provider)
        _state.langchain_done = True
