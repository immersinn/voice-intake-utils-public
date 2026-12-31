# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stream the collector's OTLP JSON lines (`logs/otel/traces*.jsonl`, `metrics*.jsonl`). Read-only.

The files are large (tens of MB each) and mostly `vi-api` health-check spans, so lines are filtered by a substring test
before they are parsed and only the spans a test asks for are kept.
"""

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from voiceintake.telemetry import SERVICE_WORKER

_STATUS_CODES = {"STATUS_CODE_UNSET": 0, "STATUS_CODE_OK": 1, "STATUS_CODE_ERROR": 2}


@dataclass(frozen=True)
class Span:
    trace_id: str
    span_id: str
    parent_id: str
    name: str
    service: str
    start_ns: int
    attrs: dict[str, Any]
    status_code: int  # 0 unset, 1 ok, 2 error


@dataclass(frozen=True)
class Telemetry:
    spans_by_trace: dict[str, list[Span]]  # vi-worker spans of the requested traces
    worker_spans: list[Span]  # vi-worker spans named in `event_names`, any trace
    oldest_ns: int | None  # start of the oldest span still on disk
    trace_files: list[Path]

    def descendants(self, trace_id: str, root: Span) -> list[Span]:
        """Spans below `root` in its trace: children and deeper."""
        children: dict[str, list[Span]] = {}
        for span in self.spans_by_trace.get(trace_id, []):
            children.setdefault(span.parent_id, []).append(span)
        found: list[Span] = []
        seen = {root.span_id}
        pending = [root.span_id]
        while pending:
            for child in children.get(pending.pop(), []):
                if child.span_id not in seen:
                    seen.add(child.span_id)
                    found.append(child)
                    pending.append(child.span_id)
        return found


def _files(directory: Path, stem: str) -> list[Path]:
    """`<stem>.jsonl` plus rotated `<stem>-<timestamp>-size.jsonl` files, oldest first (the active file last)."""
    return sorted(directory.glob(f"{stem}*.jsonl"), key=lambda p: (p.name == f"{stem}.jsonl", p.name))


def trace_files(directory: Path) -> list[Path]:
    return _files(directory, "traces")


def metric_files(directory: Path) -> list[Path]:
    return _files(directory, "metrics")


def _lines(path: Path) -> Iterator[str]:
    with path.open(encoding="utf-8") as handle:
        yield from handle


def _loads(line: str) -> dict[str, Any] | None:
    """A parsed export line; None for a blank or half-written one (the collector may be mid-append)."""
    try:
        data = json.loads(line)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _value(raw: dict[str, Any]) -> Any:
    if "stringValue" in raw:
        return raw["stringValue"]
    if "intValue" in raw:
        return int(raw["intValue"])
    if "doubleValue" in raw:
        return float(raw["doubleValue"])
    if "boolValue" in raw:
        return bool(raw["boolValue"])
    return None


def attributes(raw: list[dict[str, Any]] | None) -> dict[str, Any]:
    return {a["key"]: _value(a.get("value", {})) for a in raw or []}


def _service(resource: dict[str, Any]) -> str:
    return str(attributes(resource.get("resource", {}).get("attributes")).get("service.name", ""))


def _status_code(status: dict[str, Any] | None) -> int:
    code = (status or {}).get("code", 0)
    return _STATUS_CODES.get(code, 0) if isinstance(code, str) else int(code)


def _span(raw: dict[str, Any], service: str) -> Span:
    return Span(
        trace_id=raw.get("traceId", ""),
        span_id=raw.get("spanId", ""),
        parent_id=raw.get("parentSpanId", ""),
        name=raw.get("name", ""),
        service=service,
        start_ns=int(raw.get("startTimeUnixNano", 0)),
        attrs=attributes(raw.get("attributes")),
        status_code=_status_code(raw.get("status")),
    )


def _oldest_span_ns(files: list[Path]) -> int | None:
    """Start of the oldest span in the oldest file: the first export line is enough, files are append-only."""
    for path in files:
        for line in _lines(path):
            data = _loads(line)
            starts = [
                int(raw["startTimeUnixNano"])
                for rs in (data or {}).get("resourceSpans", [])
                for ss in rs.get("scopeSpans", [])
                for raw in ss.get("spans", [])
                if "startTimeUnixNano" in raw
            ]
            if starts:
                return min(starts)
            break  # the first line held no spans (or was unreadable); try the next file
    return None


def load_telemetry(directory: Path, wanted_traces: set[str], event_names: frozenset[str]) -> Telemetry:
    """The vi-worker spans of `wanted_traces`, plus every vi-worker span named in `event_names`."""
    files = trace_files(directory)
    by_trace: dict[str, list[Span]] = {}
    events: list[Span] = []
    for path in files:
        for line in _lines(path):
            if SERVICE_WORKER not in line:  # cheap pre-filter: most lines are vi-api health-check spans
                continue
            data = _loads(line)
            for resource in (data or {}).get("resourceSpans", []):
                service = _service(resource)
                if service != SERVICE_WORKER:
                    continue
                for scope in resource.get("scopeSpans", []):
                    for raw in scope.get("spans", []):
                        span = _span(raw, service)
                        if span.trace_id in wanted_traces:
                            by_trace.setdefault(span.trace_id, []).append(span)
                        if span.name in event_names:
                            events.append(span)
    return Telemetry(by_trace, events, _oldest_span_ns(files), files)


def _worker_metric(data: dict[str, Any] | None, name: str) -> dict[str, Any] | None:
    for resource in (data or {}).get("resourceMetrics", []):
        if _service(resource) != SERVICE_WORKER:
            continue
        for scope in resource.get("scopeMetrics", []):
            for metric in scope.get("metrics", []):
                if metric.get("name") == name:
                    return metric
    return None


def latest_worker_metrics(directory: Path, names: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    """The newest exported payload of each named vi-worker metric, `{name: metric}`; names never exported are absent."""
    found: dict[str, dict[str, Any]] = {}
    for path in reversed(metric_files(directory)):  # newest file first: older files are read only for missing names
        last_line: dict[str, str] = {}
        for line in _lines(path):
            for name in names:
                # cheap pre-filter; the payload is parsed once, below. The service check keeps another service's
                # export of the same name from hiding an earlier vi-worker one.
                if name not in found and name in line and SERVICE_WORKER in line:
                    last_line[name] = line
        for name, line in last_line.items():
            metric = _worker_metric(_loads(line), name)
            if metric is not None:
                found[name] = metric
        if len(found) == len(names):
            break
    return found


AttributeSet = tuple[tuple[str, Any], ...]  # a data point's attributes as sorted (key, value) pairs


def metric_attribute_sets(directory: Path, name: str) -> dict[str, set[AttributeSet]]:
    """`{service: attribute sets}` of every data point of the metric `name` in every export of `metrics*.jsonl`.

    Counters are cumulative per process, so the newest export of a restarted service forgets an older one's attribute
    sets; reading every export keeps them. Only the collector's OTLP files are read, not the per-process fallback files.
    """
    found: dict[str, set[AttributeSet]] = {}
    for path in metric_files(directory):
        for line in _lines(path):
            if name not in line:  # cheap pre-filter
                continue
            for resource in (_loads(line) or {}).get("resourceMetrics", []):
                service = _service(resource)
                for scope in resource.get("scopeMetrics", []):
                    for metric in scope.get("metrics", []):
                        if metric.get("name") != name:
                            continue
                        for kind in ("sum", "gauge", "histogram"):
                            for point in metric.get(kind, {}).get("dataPoints", []):
                                attrs = tuple(sorted(attributes(point.get("attributes")).items()))
                                found.setdefault(service, set()).add(attrs)
    return found


def _strings(value: Any) -> Iterator[str]:
    """Every string value (never a key) inside parsed JSON."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


@dataclass(frozen=True)
class Probe:
    """Looks for one kind of text in telemetry strings.

    `find` gets each string of at least `min_len` characters and returns a label for what it found (a recording name,
    never the text itself, so a failure does not copy a transcript or a note into the test output) or None.
    """

    min_len: int
    find: Callable[[str], str | None]


def scan_strings(directory: Path, probes: Mapping[str, Probe]) -> dict[str, list[str]]:
    """Run every probe over every string value of every JSON line of every `*.jsonl` under `directory`, in one pass.

    This is every span attribute, span event, status message, log body, log attribute and resource attribute of the
    collector's files and of the per-process fallback files. Returns `{probe: ["file:line (label)", ...]}`.
    """
    hits: dict[str, list[str]] = {name: [] for name in probes}
    if not probes:
        return hits
    smallest = min(probe.min_len for probe in probes.values())
    for path in sorted(directory.rglob("*.jsonl")):
        for number, line in enumerate(_lines(path), start=1):
            data = _loads(line)
            if data is None:
                continue
            for text in _strings(data):
                if len(text) < smallest:
                    continue
                for name, probe in probes.items():
                    if len(text) >= probe.min_len and (label := probe.find(text)) is not None:
                        hits[name].append(f"{path.name}:{number} ({label})")
    return hits
