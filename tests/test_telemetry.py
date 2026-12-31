# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for voiceintake.telemetry (task 3.1, 3.4, 7.9)."""

import asyncio
import json
import logging
import os
import subprocess
import sys
from collections.abc import Iterator, MutableMapping
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.instrumentation.utils import is_instrumentation_enabled
from opentelemetry.sdk._logs.export import LogRecordExportResult
from opentelemetry.sdk.metrics.export import MetricExportResult
from opentelemetry.sdk.trace.export import SpanExportResult
from sqlalchemy import create_engine, text

from voiceintake import telemetry
from voiceintake.config import Settings

APP_SCRIPT = Path(__file__).with_name("telemetry_app_script.py")
MISSING_PATH = "/api/recordings/00000000-0000-0000-0000-000000000000"
SPAN_KEYS = ("http.request.method", "http.route", "http.response.status_code", "url.path", "url.scheme")
SECRET = "s3cretpw"  # noqa: S105 -- fake password, to prove it never reaches the logs


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:  # pyright: ignore[reportUnusedFunction]
    telemetry.reset_telemetry_for_tests()
    yield
    telemetry.reset_telemetry_for_tests()


def make_settings(tmp_path: Path, endpoint: str = "") -> Settings:
    return Settings(_env_file=None, LOGS_DIR=str(tmp_path / "logs"), OTEL_EXPORTER_OTLP_ENDPOINT=endpoint)  # pyright: ignore[reportCallIssue]


def read_rows(path: Path | None) -> list[dict[str, Any]]:
    assert path is not None
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_jsonl_span_and_error(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    telemetry.init_telemetry(telemetry.SERVICE_CLI, settings)
    tracer = telemetry.get_tracer("t")
    with tracer.start_as_current_span("parent", attributes={telemetry.ATTR_RECORDING_ID: "r1"}):
        with tracer.start_as_current_span("child") as child:
            telemetry.record_error(child, "io_error", OSError("boom"))
        with tracer.start_as_current_span("plain") as plain:
            telemetry.record_error(plain, "db_error")
    path = telemetry.jsonl_path()
    telemetry.shutdown_telemetry()
    assert path is not None
    assert path.parent == tmp_path / "logs" / "otel"
    assert path.name.startswith("vi-cli-")
    spans = {r["name"]: r for r in read_rows(path) if r["kind"] == "span"}
    parent, child_row, plain_row = spans["parent"], spans["child"], spans["plain"]
    assert len(parent["trace_id"]) == 32
    assert len(parent["span_id"]) == 16
    assert parent["parent_span_id"] is None
    assert child_row["parent_span_id"] == parent["span_id"]
    assert child_row["trace_id"] == parent["trace_id"]
    assert parent["attributes"]["vi.recording_id"] == "r1"
    assert child_row["attributes"]["vi.error_code"] == "io_error"
    assert child_row["status"]["code"] == "ERROR"
    assert child_row["events"][0]["name"] == "exception"
    assert plain_row["status"] == {"code": "ERROR", "description": "db_error"}
    assert plain_row["events"] == []
    assert parent["start_time"] < parent["end_time"]
    assert child_row["resource"]["service.name"] == "vi-cli"
    assert "service.instance.id" in child_row["resource"]


def test_init_is_idempotent(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    telemetry.init_telemetry("vi-api", settings)
    assert telemetry.is_initialized()
    first = telemetry.get_tracer("x")
    telemetry.init_telemetry("vi-worker", settings)
    handlers = len(logging.getLogger().handlers)
    telemetry.init_telemetry("vi-worker", settings)
    assert len(logging.getLogger().handlers) == handlers
    assert telemetry.jsonl_path() is not None
    assert telemetry.jsonl_path().name.startswith("vi-api-")  # pyright: ignore[reportOptionalMemberAccess]
    assert first is not None
    telemetry.shutdown_telemetry()
    assert not telemetry.is_initialized()
    telemetry.shutdown_telemetry()  # no-op when not initialised


def test_current_trace_id_outside_span() -> None:
    assert telemetry.current_trace_id() is None


def test_current_trace_id_in_span(tmp_path: Path) -> None:
    telemetry.init_telemetry("vi-cli", make_settings(tmp_path))
    with telemetry.get_tracer("t").start_as_current_span("s") as span:
        tid = telemetry.current_trace_id()
        assert tid is not None
        assert len(tid) == 32
        assert tid == format(span.get_span_context().trace_id, "032x")
    assert telemetry.current_trace_id() is None


def test_json_logging_carries_trace_ids(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    telemetry.init_telemetry("vi-cli", make_settings(tmp_path))
    log = logging.getLogger("voiceintake.test")
    log.info("outside")
    with telemetry.get_tracer("t").start_as_current_span("s") as span:
        log.info("inside %s", "span")
        try:
            raise ValueError("bad")
        except ValueError:
            log.exception("failed")
    path = telemetry.jsonl_path()
    telemetry.shutdown_telemetry()
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    by_msg = {line["msg"]: line for line in lines}
    assert set(by_msg["outside"]) == {"ts", "level", "logger", "msg"}
    inside = by_msg["inside span"]
    assert inside["trace_id"] == format(span.get_span_context().trace_id, "032x")
    assert inside["span_id"] == format(span.get_span_context().span_id, "016x")
    assert inside["level"] == "INFO"
    assert inside["logger"] == "voiceintake.test"
    assert "ValueError" in by_msg["failed"]["exc"]
    logs = {r["msg"]: r for r in read_rows(path) if r["kind"] == "log"}
    assert logs["inside span"]["trace_id"] == inside["trace_id"]
    assert logs["outside"]["trace_id"] is None


def test_otlp_unreachable_falls_back_to_jsonl(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    settings = make_settings(tmp_path, "http://127.0.0.1:1/")
    telemetry.init_telemetry("vi-cli", settings, otlp_timeout_s=0.5)
    with telemetry.get_tracer("t").start_as_current_span("fallback-span", attributes={"a": 1}):
        pass
    path = telemetry.jsonl_path()
    assert path is not None
    assert not path.exists()
    with caplog.at_level(logging.WARNING, logger="voiceintake.telemetry"):
        telemetry.shutdown_telemetry()
    assert telemetry.fell_back_to_jsonl()
    assert path.exists()
    assert [r["name"] for r in read_rows(path) if r["kind"] == "span"] == ["fallback-span"]
    assert len([r for r in caplog.records if "falling back" in r.getMessage()]) == 1


class _Failing:
    def __init__(self, result: Any = None, raises: bool = False) -> None:
        self.result, self.raises, self.calls = result, raises, 0

    def export(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        if self.raises:
            raise RuntimeError("down")
        return self.result

    def shutdown(self, *args: Any, **kwargs: Any) -> None:
        return None


@pytest.mark.parametrize(
    ("cls", "ok", "fail"),
    [
        (telemetry.FallbackSpanExporter, SpanExportResult.SUCCESS, SpanExportResult.FAILURE),
        (telemetry.FallbackMetricExporter, MetricExportResult.SUCCESS, MetricExportResult.FAILURE),
        (telemetry.FallbackLogExporter, LogRecordExportResult.SUCCESS, LogRecordExportResult.FAILURE),
    ],
)
def test_fallback_exporters(cls: Any, ok: Any, fail: Any) -> None:
    # primary succeeds: local untouched
    decision = telemetry.FallbackDecision()
    primary, local = _Failing(ok), _Failing(ok)
    exp = cls(primary, local, decision)
    assert exp.export([]) == ok
    assert local.calls == 0
    assert not decision.fallen_back
    # primary raises: the decision flips and the local exporter takes the batch, then everything after it
    primary, local = _Failing(raises=True), _Failing(ok)
    decision = telemetry.FallbackDecision()
    exp = cls(primary, local, decision)
    assert exp.export([]) == ok
    assert exp.export([]) == ok
    assert primary.calls == 1
    assert local.calls == 2
    assert decision.fallen_back
    # primary returns FAILURE
    primary, local = _Failing(fail), _Failing(ok)
    exp = cls(primary, local, telemetry.FallbackDecision())
    assert exp.export([]) == ok
    assert exp.force_flush() is True
    exp.shutdown()


def test_fallback_retries_otlp_after_cooldown_and_recovers() -> None:
    now = [100.0]
    decision = telemetry.FallbackDecision(retry_after_s=60.0, clock=lambda: now[0])
    primary = _Failing(raises=True)
    local = _Failing(SpanExportResult.SUCCESS)
    exp: Any = telemetry.FallbackSpanExporter(primary, local, decision)  # pyright: ignore[reportArgumentType]
    assert exp.export([]) == SpanExportResult.SUCCESS
    assert decision.fallen_back and primary.calls == 1 and local.calls == 1
    now[0] += 30.0  # inside the cooldown: OTLP is not tried again
    assert exp.export([]) == SpanExportResult.SUCCESS
    assert primary.calls == 1 and local.calls == 2
    now[0] += 31.0  # cooldown over: OTLP tried again, still failing, trips again
    assert exp.export([]) == SpanExportResult.SUCCESS
    assert primary.calls == 2 and local.calls == 3 and decision.fallen_back
    now[0] += 61.0
    exp.primary = _Failing(SpanExportResult.SUCCESS)  # collector is back
    assert exp.export([]) == SpanExportResult.SUCCESS
    assert not decision.fallen_back and local.calls == 3
    decision.recover()  # idempotent when not tripped
    assert not decision.fallen_back


def test_jsonl_sink_write_failure(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    sink = telemetry.JsonlSink(blocker / "sub" / "x.jsonl")
    assert sink.write([{"a": 1}]) is False
    assert sink.write([]) is True
    exp = telemetry.JsonlSpanExporter(sink)
    assert exp.export([]) == SpanExportResult.SUCCESS
    assert telemetry.JsonlMetricExporter(sink).force_flush() is True
    assert telemetry.JsonlLogExporter(sink).force_flush() is True
    telemetry.JsonlSpanExporter(sink).shutdown()
    telemetry.JsonlMetricExporter(sink).shutdown()
    telemetry.JsonlLogExporter(sink).shutdown()


def test_uninitialised_helpers_are_noops() -> None:
    assert telemetry.get_tracer("x") is not None
    assert telemetry.get_meter("x") is not None
    assert telemetry.jsonl_path() is None


def test_instrument_wrappers_are_idempotent(tmp_path: Path) -> None:
    telemetry.init_telemetry("vi-api", make_settings(tmp_path))
    engine = create_engine("sqlite://")
    telemetry.instrument_sqlalchemy(engine)
    telemetry.instrument_sqlalchemy(engine)
    telemetry.instrument_httpx()
    telemetry.instrument_httpx()
    with engine.connect() as conn:
        conn.execute(text("select 1"))
    path = telemetry.jsonl_path()
    telemetry.shutdown_telemetry()
    names = [r["name"] for r in read_rows(path) if r["kind"] == "span"]
    assert names.count("select") == 1


@pytest.mark.parametrize(
    ("path", "untraced"),
    [("/api/health", True), ("/api/healthy-looking", False), ("/api/recordings", False), ("", False)],
)
def test_untraced_request_matches_only_the_health_check(path: str, untraced: bool) -> None:
    scope: MutableMapping[str, Any] = {"type": "http", "path": path}
    assert telemetry.untraced_request(scope) is untraced


def test_untraced_requests_middleware_suppresses_instrumentation_only_for_health() -> None:
    seen: dict[tuple[str, str], bool] = {}

    async def inner(scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        seen[scope["type"], scope.get("path", "")] = is_instrumentation_enabled()

    async def run() -> None:
        app = telemetry.UntracedRequests(inner)  # pyright: ignore[reportArgumentType]
        for scope in (
            {"type": "http", "path": "/api/health"},
            {"type": "http", "path": "/api/stats"},
            {"type": "lifespan"},
            {"type": "websocket", "path": "/api/health"},
        ):
            await app(scope, None, None)  # pyright: ignore[reportArgumentType]

    asyncio.run(run())
    # only an HTTP request to the health check runs with instrumentation off
    assert seen == {
        ("http", "/api/health"): False,
        ("http", "/api/stats"): True,
        ("lifespan", ""): True,
        ("websocket", "/api/health"): True,
    }
    assert is_instrumentation_enabled()  # the suppression ends with the request


def run_real_app(tmp_path: Path, database_url: str, mode: str) -> tuple[list[dict[str, Any]], str]:
    """Run the real app in a fresh process (tests/telemetry_app_script.py) and return its JSONL rows and stdout.

    FastAPI's built-in telemetry reads the global OTel providers, which can be set only once per process.
    """
    logs = tmp_path / "logs"
    done = subprocess.run(  # noqa: S603 -- current interpreter, fixed script, test-controlled arguments
        [sys.executable, "-I", str(APP_SCRIPT), str(logs), database_url, mode],
        cwd=tmp_path,  # no .env here, so importing the app cannot pick up real settings
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    (path,) = (logs / "otel").glob("vi-api-*.jsonl")
    return read_rows(path), done.stdout


def last_metric_per_series(rows: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    """The cumulative data points of one metric, the last export of each attribute set."""
    points = [r for r in rows if r["kind"] == "metric" and r["name"] == name]
    return list({json.dumps(r["attributes"], sort_keys=True): r for r in points}.values())


@pytest.mark.usefixtures("migrated_engine")  # the query route needs the schema
def test_real_app_server_spans_and_http_metrics(db_url: str, tmp_path: Path) -> None:
    """Pins what FastAPI's built-in telemetry gives the real app (round 10 Q4, design row 51)."""
    rows, _ = run_real_app(tmp_path, db_url, "up")
    spans = [r for r in rows if r["kind"] == "span"]
    # The server spans are the roots; the three health checks add none, and neither does their SELECT 1.
    roots = {r["name"]: r for r in spans if r["parent_span_id"] is None}
    assert set(roots) == {"GET /api/recordings/{recording_id}", "GET /api/stats"}
    assert not [r for r in spans if r["attributes"].get("url.path") == "/api/health"]
    assert {r["resource"]["service.name"] for r in spans} == {"vi-api"}

    missing = roots["GET /api/recordings/{recording_id}"]
    assert {k: missing["attributes"][k] for k in SPAN_KEYS} == {
        "http.request.method": "GET",
        "http.route": "/api/recordings/{recording_id}",
        "http.response.status_code": 404,
        "url.path": MISSING_PATH,
        "url.scheme": "http",
    }
    assert missing["status"]["code"] == "UNSET"  # a 4xx is the client's error, not the server's
    assert "error.type" not in missing["attributes"]
    children = [r for r in spans if r["parent_span_id"] == missing["span_id"]]
    assert children, "the request's operation spans (fastapi.endpoint, queries) hang under the server span"

    failed = roots["GET /api/stats"]
    assert failed["attributes"]["http.response.status_code"] == 500
    assert failed["attributes"]["error.type"] == "RuntimeError"
    assert failed["status"]["code"] == "ERROR"

    duration = last_metric_per_series(rows, "http.server.request.duration")
    assert {(r["attributes"]["http.route"], r["attributes"]["http.response.status_code"]) for r in duration} == {
        ("/api/recordings/{recording_id}", 404),
        ("/api/stats", 500),
    }
    assert all(r["type"] == "histogram" and r["unit"] == "s" and r["count"] == 1 for r in duration)
    by_route = {r["attributes"]["http.route"]: r["attributes"] for r in duration}
    assert by_route["/api/stats"]["error.type"] == "RuntimeError"
    assert {"http.request.method", "url.scheme"} <= set(by_route["/api/stats"])
    assert "error.type" not in by_route["/api/recordings/{recording_id}"]
    (active,) = last_metric_per_series(rows, "http.server.active_requests")
    assert active["type"] == "sum"
    assert active["unit"] == "{request}"
    assert active["attributes"] == {"url.scheme": "http", "http.request.method": "GET"}
    assert active["value"] == 0  # every request finished


def test_real_app_failed_health_check_is_logged_not_traced(tmp_path: Path) -> None:
    rows, stdout = run_real_app(tmp_path, f"postgresql+psycopg://vi:{SECRET}@127.0.0.1:1/vi", "down")
    spans = [r for r in rows if r["kind"] == "span"]
    (stats,) = [r for r in spans if r["parent_span_id"] is None]  # the 503 on the query route; no health span
    assert stats["name"] == "GET /api/stats"
    assert stats["attributes"]["http.response.status_code"] == 503
    assert stats["attributes"]["error.type"] == "503"  # handled by the error handler: no exception reaches the span
    assert stats["status"]["code"] == "ERROR"
    assert not [r for r in spans if "health" in json.dumps(r)]
    assert {r["attributes"]["http.route"] for r in last_metric_per_series(rows, "http.server.request.duration")} == {
        "/api/stats"
    }
    message = "health check failed: the database probe raised OperationalError"
    logged = [r for r in rows if r["kind"] == "log" and r["msg"] == message]
    assert len(logged) == 3  # one per health check, in the process's own JSONL file (no collector in this test)
    assert {(r["level"], r["trace_id"], r["span_id"]) for r in logged} == {("WARN", None, None)}
    on_stdout = [json.loads(line) for line in stdout.splitlines() if line.startswith("{")]
    assert [(r["level"], r["logger"]) for r in on_stdout if r["msg"] == message] == [
        ("WARNING", "voiceintake.api.routers.system")
    ] * 3
    assert SECRET not in stdout
    assert not [r for r in rows if r["kind"] == "log" and SECRET in json.dumps(r)]


def test_instrument_langchain_is_idempotent_and_keeps_content_out_of_spans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from langchain_core.runnables import RunnableLambda

    # whatever the environment asked for, the instrumentation switches content capture off
    monkeypatch.setenv("TRACELOOP_TRACE_CONTENT", "true")
    monkeypatch.setenv("ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE", "content")
    telemetry.init_telemetry("vi-worker", make_settings(tmp_path))
    telemetry.instrument_langchain()
    telemetry.instrument_langchain()
    assert os.environ["TRACELOOP_TRACE_CONTENT"] == "false"
    assert os.environ["ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE"] == "metadata_only"

    def upper(text: str) -> str:
        return text.upper()

    step = RunnableLambda(upper, name="shout")
    assert step.invoke("private words") == "PRIVATE WORDS"
    monkeypatch.setenv("TRACELOOP_TRACE_CONTENT", "true")  # control: the switch is what keeps the content out
    assert step.invoke("other words") == "OTHER WORDS"
    path = telemetry.jsonl_path()
    telemetry.shutdown_telemetry()
    spans = [r for r in read_rows(path) if r["kind"] == "span" and "shout" in r["name"]]
    assert len(spans) == 2  # one handler per run: the second call did not instrument twice
    inputs = [json.dumps(span["attributes"]) for span in spans]
    assert "private words" not in inputs[0] and "PRIVATE WORDS" not in inputs[0]
    assert "other words" in inputs[1]
