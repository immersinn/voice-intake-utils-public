# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live stack: spans, metrics and Jaeger for the transcription runs (UAT M2 step 8)."""

import time
from datetime import datetime
from typing import Any

import httpx
import pytest

from voiceintake.telemetry import ATTR_STT_AUDIO_SECONDS, ATTR_STT_MODEL, SERVICE_WORKER

from .otel_files import Telemetry, _loads, attributes, latest_worker_metrics, metric_files, trace_files
from .stack import (
    JAEGER_URL,
    MAX_RTF,
    OTEL_DIR,
    Case,
    Stack,
    compose_unavailable_reason,
    container_id,
    docker_inspect,
)

pytestmark = pytest.mark.live

STAGE_SPANS = ("stt.decode", "stt.vad", "stt.recognize")
STT_METRICS = ("vi.stt.rtf", "vi.stt.audio_seconds")
AUDIO_SECONDS_TOLERANCE = 0.5
METRICS_FLUSH_MARGIN_S = 15  # the collector's file exporter writes shortly after it receives an export


def _created(case: Case) -> datetime:
    return datetime.fromisoformat(case.transcript["created_at"])


def test_transcribe_job_span_has_decode_vad_and_recognize_below_it(done_case: Case, telemetry: Telemetry) -> None:
    transcript = done_case.transcript
    trace_id = done_case.trace_id
    assert trace_id, f"{done_case.name}: the done transcript has no trace_id"
    spans = telemetry.spans_by_trace.get(trace_id, [])
    if not spans:
        created = _created(done_case)
        oldest = telemetry.oldest_ns
        if oldest is not None and created.timestamp() * 1e9 < oldest:
            oldest_at = datetime.fromtimestamp(oldest / 1e9).astimezone().isoformat()
            pytest.skip(
                f"{done_case.name}: trace {trace_id} rotated out of logs/otel "
                f"(transcript created {created.isoformat()}, oldest span on disk {oldest_at})"
            )
        files = [p.name for p in telemetry.trace_files]
        pytest.fail(f"{done_case.name}: no {SERVICE_WORKER} span for trace {trace_id} in {files}", pytrace=False)

    problems = []
    jobs = [s for s in spans if s.name == "transcribe.job"]
    if len(jobs) != 1:
        problems.append(f"{len(jobs)} transcribe.job spans from {SERVICE_WORKER} in the trace, expected 1")
    else:
        job = jobs[0]
        below = {s.name for s in telemetry.descendants(trace_id, job)}
        missing = [name for name in STAGE_SPANS if name not in below]
        if missing:
            problems.append(f"no {missing} span below transcribe.job (found {sorted(below)})")
        if job.attrs.get(ATTR_STT_MODEL) != transcript["model_name"]:
            problems.append(
                f"{ATTR_STT_MODEL} is {job.attrs.get(ATTR_STT_MODEL)!r}, transcript model {transcript['model_name']!r}"
            )
        audio = job.attrs.get(ATTR_STT_AUDIO_SECONDS)
        if not isinstance(audio, float) or abs(audio - transcript["duration_s"]) > AUDIO_SECONDS_TOLERANCE:
            problems.append(f"{ATTR_STT_AUDIO_SECONDS} is {audio!r}, recording duration {transcript['duration_s']}")
        if job.status_code == 2:
            problems.append("the transcribe.job span has an error status")
    errors = sorted({s.name for s in spans if s.status_code == 2})
    if errors:
        problems.append(f"spans with an error status in the trace: {errors}")
    assert not problems, f"{done_case.name} (trace {trace_id}):\n  " + "\n  ".join(problems)


def _wait_for_worker_metrics(stack: Stack) -> dict[str, Any]:
    """The worker exports every METRICS_GAUGE_S, so on a freshly seeded stack the first export can still be due."""
    deadline = time.monotonic() + 2 * int(stack.config.get("METRICS_GAUGE_S", 30)) + METRICS_FLUSH_MARGIN_S
    while True:
        found = latest_worker_metrics(OTEL_DIR, STT_METRICS) if metric_files(OTEL_DIR) else {}
        if all(name in found for name in STT_METRICS) or time.monotonic() > deadline:
            return found
        time.sleep(1)


def test_stt_metrics_are_exported_by_the_worker(stack: Stack) -> None:
    found = _wait_for_worker_metrics(stack)
    assert metric_files(OTEL_DIR), f"no metrics*.jsonl in {OTEL_DIR}"
    missing = [name for name in STT_METRICS if name not in found]
    assert not missing, f"{SERVICE_WORKER} never exported {missing} to logs/otel/metrics*.jsonl"

    model = stack.config["STT_MODEL"]
    rtf: list[dict[str, Any]] = found["vi.stt.rtf"].get("histogram", {}).get("dataPoints", [])
    audio: list[dict[str, Any]] = found["vi.stt.audio_seconds"].get("sum", {}).get("dataPoints", [])
    rtf_points = [p for p in rtf if attributes(p.get("attributes")).get(ATTR_STT_MODEL) == model]
    audio_points = [p for p in audio if attributes(p.get("attributes")).get(ATTR_STT_MODEL) == model]
    assert rtf_points, f"vi.stt.rtf has no data point for {ATTR_STT_MODEL}={model}: {rtf}"
    assert audio_points, f"vi.stt.audio_seconds has no data point for {ATTR_STT_MODEL}={model}: {audio}"
    assert all(int(p["count"]) > 0 for p in rtf_points), f"vi.stt.rtf recorded no values: {rtf_points}"
    assert all(float(p["max"]) < MAX_RTF for p in rtf_points), f"vi.stt.rtf max is not below {MAX_RTF}: {rtf_points}"
    assert all(float(p.get("asDouble", p.get("asInt", 0))) > 0 for p in audio_points), (
        f"no audio seconds: {audio_points}"
    )


def test_newest_transcript_trace_is_in_jaeger_under_the_worker(stack: Stack) -> None:
    done = stack.with_status("done")
    assert done, "no done transcripts"
    newest = max(done, key=_created)
    assert newest.trace_id, f"{newest.name}: the done transcript has no trace_id"
    try:
        response = httpx.get(f"{JAEGER_URL}/api/traces/{newest.trace_id}", timeout=5)
    except httpx.TransportError as exc:
        pytest.skip(f"Jaeger is not reachable at {JAEGER_URL} (start it with the `tracing` profile): {exc!r}")
    if response.status_code == 404:
        reason = compose_unavailable_reason()
        cid = "" if reason else container_id("jaeger", "tracing")
        if not cid:
            why = reason or "no jaeger container"
            pytest.skip(f"Jaeger has no trace {newest.trace_id} and its start time cannot be read ({why})")
        started = datetime.fromisoformat(docker_inspect(cid, "{{.State.StartedAt}}"))
        if _created(newest) < started:
            pytest.skip(
                f"{newest.name}: trace predates Jaeger's start ({started.isoformat()}); Jaeger keeps traces in memory"
            )
        pytest.fail(
            f"{newest.name}: Jaeger (up since {started.isoformat()}) has no trace {newest.trace_id}", pytrace=False
        )
    assert response.status_code == 200, f"Jaeger answered {response.status_code}: {response.text[:300]}"
    trace = response.json()["data"][0]
    services = {trace["processes"][s["processID"]]["serviceName"] for s in trace["spans"]}
    operations = {s["operationName"] for s in trace["spans"]}
    assert SERVICE_WORKER in services, (
        f"{newest.name}: Jaeger shows services {sorted(services)}, expected {SERVICE_WORKER}"
    )
    assert "transcribe.job" in operations, f"{newest.name}: Jaeger operations {sorted(operations)} lack transcribe.job"


def test_health_checks_are_not_traced_since_the_api_started(compose_ready: None) -> None:
    """R1 (round 10 Q2): the Compose health checks hit /api/health every few seconds; none may reach the traces."""
    cid = container_id("api")
    assert cid, "no api container (is the stack up? `make compose-up`)"
    started_ns = datetime.fromisoformat(docker_inspect(cid, "{{.State.StartedAt}}")).timestamp() * 1e9
    traced = 0
    for path in trace_files(OTEL_DIR):
        if path.stat().st_mtime * 1e9 < started_ns:  # rotated before this api container started
            continue
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                if '"/api/health"' not in line:
                    continue
                for rs in (_loads(line) or {}).get("resourceSpans", []):  # the collector may be mid-append
                    for ss in rs.get("scopeSpans", []):
                        for span in ss.get("spans", []):
                            path_attr = attributes(span.get("attributes")).get("url.path")
                            if path_attr == "/api/health" and int(span["startTimeUnixNano"]) > started_ns:
                                traced += 1
    assert traced == 0, f"{traced} /api/health span(s) since the api container started"
