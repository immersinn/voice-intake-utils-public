# SPDX-License-Identifier: AGPL-3.0-or-later
"""Metric instruments (design D18), created lazily from the global meter so `init_telemetry` can run first."""

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal

from opentelemetry.metrics import Meter, Observation

from voiceintake.telemetry import get_meter

Kind = Literal["counter", "histogram", "observable_gauge"]


@dataclass(frozen=True)
class MetricSpec:
    name: str
    kind: Kind
    attributes: tuple[str, ...]
    unit: str = ""
    description: str = ""
    buckets: tuple[float, ...] | None = None  # histogram bucket bounds; None keeps the SDK default (0, 5, 10, 25, ...)


METRICS: dict[str, MetricSpec] = {
    spec.name: spec
    for spec in (
        MetricSpec("vi.transfer.files", "counter", ("outcome",), description="Files per copy outcome"),
        MetricSpec("vi.transfer.failures", "counter", ("error_code",), description="Failed transfers"),
        MetricSpec(
            "vi.stt.rtf",
            "histogram",
            ("stt.model",),
            description="Real-time factor of transcription",
            buckets=(0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0),  # real runs sit at 0.1-0.25
        ),
        MetricSpec("vi.stt.audio_seconds", "counter", ("stt.model",), "s", "Seconds of audio transcribed"),
        MetricSpec("vi.tagging.latency_ms", "histogram", ("llm.model",), "ms", "Tagging latency"),
        MetricSpec("vi.tagging.tokens", "counter", ("direction", "llm.model"), description="LLM tokens"),
        MetricSpec("vi.tagging.repairs", "counter", ("error_code",), description="Classifier repair attempts"),
        MetricSpec("vi.jobs.failed", "counter", ("kind", "error_code"), description="Failed jobs"),
        MetricSpec("vi.review.pending", "observable_gauge", ("bucket",), description="Pending suggestions"),
        MetricSpec(
            "vi.review.decisions",
            "counter",
            ("action", "bucket", "method", "transcript_issue"),
            description="Stored review decisions (no text, no ids)",
        ),
    )
}

_lock = threading.RLock()
_meter: Meter | None = None
_cache: dict[str, Any] = {}
_gauge_callback: Callable[[], dict[str, int | float]] | None = None


def _sync_meter() -> Meter:
    """Return the current meter; if telemetry was re-initialised, drop cached instruments and rebuild the gauge."""
    global _meter
    meter = get_meter("voiceintake")
    if meter is not _meter:
        _meter = meter
        _cache.clear()
        if _gauge_callback is not None:
            _create_gauge(meter, _gauge_callback)
    return meter


def _instrument(name: str) -> Any:
    with _lock:
        meter = _sync_meter()
        if name not in _cache:
            spec = METRICS[name]
            if spec.kind == "counter":
                _cache[name] = meter.create_counter(name, unit=spec.unit, description=spec.description)
            else:
                _cache[name] = meter.create_histogram(
                    name,
                    unit=spec.unit,
                    description=spec.description,
                    explicit_bucket_boundaries_advisory=spec.buckets,
                )
        return _cache[name]


class _Lazy:
    """Stand-in for an instrument that resolves the real one on every call (safe across re-initialisation)."""

    def __init__(self, name: str) -> None:
        self.name = name

    def add(self, amount: int | float, attributes: dict[str, Any] | None = None) -> None:
        _instrument(self.name).add(amount, attributes)

    def record(self, amount: int | float, attributes: dict[str, Any] | None = None) -> None:
        _instrument(self.name).record(amount, attributes)


transfer_files = _Lazy("vi.transfer.files")
transfer_failures = _Lazy("vi.transfer.failures")
stt_rtf = _Lazy("vi.stt.rtf")
stt_audio_seconds = _Lazy("vi.stt.audio_seconds")
tagging_latency_ms = _Lazy("vi.tagging.latency_ms")
tagging_tokens = _Lazy("vi.tagging.tokens")
tagging_repairs = _Lazy("vi.tagging.repairs")
jobs_failed = _Lazy("vi.jobs.failed")
review_decisions = _Lazy("vi.review.decisions")


def _create_gauge(meter: Meter, callback: Callable[[], dict[str, int | float]]) -> None:
    def observe(_options: Any) -> Iterable[Observation]:
        return [Observation(value, {"bucket": bucket}) for bucket, value in callback().items()]

    spec = METRICS["vi.review.pending"]
    _cache[spec.name] = meter.create_observable_gauge(spec.name, callbacks=[observe], description=spec.description)


def register_review_pending_gauge(callback: Callable[[], dict[str, int | float]]) -> None:
    """Observe `vi.review.pending`; `callback` returns `{bucket: value}` on each metrics export."""
    global _gauge_callback
    with _lock:
        _gauge_callback = callback
        _create_gauge(_sync_meter(), callback)
