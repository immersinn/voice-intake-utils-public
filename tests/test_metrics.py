# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for voiceintake.metrics (task 3.4): names and attribute keys match design D18."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from voiceintake import metrics, telemetry
from voiceintake.config import Settings

# Written out literally from the D18 "Metrics" table.
D18 = {
    "vi.transfer.files": ("counter", ("outcome",)),
    "vi.transfer.failures": ("counter", ("error_code",)),
    "vi.stt.rtf": ("histogram", ("stt.model",)),
    "vi.stt.audio_seconds": ("counter", ("stt.model",)),
    "vi.tagging.latency_ms": ("histogram", ("llm.model",)),
    "vi.tagging.tokens": ("counter", ("direction", "llm.model")),
    "vi.tagging.repairs": ("counter", ("error_code",)),
    "vi.jobs.failed": ("counter", ("kind", "error_code")),
    "vi.review.pending": ("observable_gauge", ("bucket",)),
    "vi.review.decisions": ("counter", ("action", "bucket", "method", "transcript_issue")),
}


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:  # pyright: ignore[reportUnusedFunction]
    telemetry.reset_telemetry_for_tests()
    metrics._gauge_callback = None  # pyright: ignore[reportPrivateUsage]
    yield
    telemetry.reset_telemetry_for_tests()
    metrics._gauge_callback = None  # pyright: ignore[reportPrivateUsage]


def init(tmp_path: Path) -> None:
    telemetry.init_telemetry(
        "vi-worker",
        Settings(_env_file=None, LOGS_DIR=str(tmp_path), OTEL_EXPORTER_OTLP_ENDPOINT=""),  # pyright: ignore[reportCallIssue]
    )


def metric_rows(path: Path | None) -> list[dict[str, Any]]:
    import json

    assert path is not None
    return [r for r in map(json.loads, path.read_text().splitlines()) if r["kind"] == "metric"]


def test_metrics_match_d18() -> None:
    assert {n: (s.kind, s.attributes) for n, s in metrics.METRICS.items()} == D18
    assert all(n == s.name for n, s in metrics.METRICS.items())


def test_every_instrument_records(tmp_path: Path) -> None:
    init(tmp_path)
    metrics.transfer_files.add(1, {"outcome": "copied"})
    metrics.transfer_failures.add(1, {"error_code": "io_error"})
    metrics.stt_rtf.record(0.1, {"stt.model": "m"})
    metrics.stt_audio_seconds.add(12.5, {"stt.model": "m"})
    metrics.tagging_latency_ms.record(350, {"llm.model": "l"})
    metrics.tagging_tokens.add(100, {"direction": "input", "llm.model": "l"})
    metrics.tagging_repairs.add(1, {"error_code": "schema_error"})
    metrics.jobs_failed.add(1, {"kind": "tag", "error_code": "auth_error"})
    metrics.review_decisions.add(
        1, {"action": "accept", "bucket": "low", "method": "single", "transcript_issue": "true"}
    )
    path = telemetry.jsonl_path()
    telemetry.shutdown_telemetry()
    rows = metric_rows(path)
    names = {r["name"] for r in rows}
    assert names == {n for n in D18 if n != "vi.review.pending"}
    hist = next(r for r in rows if r["name"] == "vi.stt.rtf")
    assert hist["type"] == "histogram"
    assert hist["count"] == 1
    assert hist["attributes"] == {"stt.model": "m"}
    # sub-1 bounds, so real RTFs (0.1-0.25) spread over buckets instead of all landing in the SDK's first one (0-5)
    assert hist["explicit_bounds"] == list(metrics.METRICS["vi.stt.rtf"].buckets or ())
    assert hist["explicit_bounds"][:3] == [0.05, 0.1, 0.15]
    counter = next(r for r in rows if r["name"] == "vi.transfer.files")
    assert counter["type"] == "sum"
    assert counter["value"] == 1
    assert counter["resource"]["service.name"] == "vi-worker"


def test_review_decisions_counts_each_attribute_combination(tmp_path: Path) -> None:
    init(tmp_path)
    # the "Decision counter" scenario: one single accept with the transcript-problem box ticked, ten bulk accepts
    metrics.review_decisions.add(
        1, {"action": "accept", "bucket": "low", "method": "single", "transcript_issue": "true"}
    )
    for _ in range(10):
        metrics.review_decisions.add(
            1, {"action": "accept", "bucket": "high", "method": "bulk", "transcript_issue": "false"}
        )
    path = telemetry.jsonl_path()
    telemetry.shutdown_telemetry()
    rows = [r for r in metric_rows(path) if r["name"] == "vi.review.decisions"]
    assert {r["type"] for r in rows} == {"sum"}
    keys = ("action", "bucket", "method", "transcript_issue")
    assert {tuple(r["attributes"][k] for k in keys): r["value"] for r in rows} == {
        ("accept", "low", "single", "true"): 1,
        ("accept", "high", "bulk", "false"): 10,
    }
    assert all(set(r["attributes"]) == set(keys) for r in rows)  # no id, no text


def test_gauge_callback_invoked_on_export(tmp_path: Path) -> None:
    calls: list[int] = []

    def cb() -> dict[str, int | float]:
        calls.append(1)
        return {"high": 3, "low": 2, "new": 1}

    init(tmp_path)
    metrics.register_review_pending_gauge(cb)
    path = telemetry.jsonl_path()
    telemetry.shutdown_telemetry()
    assert calls
    rows = [r for r in metric_rows(path) if r["name"] == "vi.review.pending"]
    assert {r["attributes"]["bucket"]: r["value"] for r in rows} == {"high": 3, "low": 2, "new": 1}
    assert rows[0]["type"] == "gauge"


def test_gauge_survives_reinit(tmp_path: Path) -> None:
    init(tmp_path / "a")
    metrics.register_review_pending_gauge(lambda: {"high": 1})
    telemetry.shutdown_telemetry()
    init(tmp_path / "b")
    metrics.transfer_files.add(1, {"outcome": "copied"})
    path = telemetry.jsonl_path()
    telemetry.shutdown_telemetry()
    rows = metric_rows(path)
    assert {r["name"] for r in rows} == {"vi.transfer.files", "vi.review.pending"}


def test_recording_before_init_is_a_noop() -> None:
    metrics.transfer_files.add(1, {"outcome": "copied"})
    metrics.stt_rtf.record(1.0)
