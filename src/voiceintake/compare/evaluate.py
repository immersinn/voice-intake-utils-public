# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare metrics RUN` (task 4.4; design D6, D7 to D9, D12; spec "Reference-free metrics").

Reads the run's `sample.json`, `run.json` and `hyp/` files, aligns every recording where all models are done, and
writes `spans.jsonl` (every span with its texts, D6) and `metrics.json` (text-free). Recordings with a pair that is not
done, or whose hypotheses cannot be read or do not share the baseline's segments, are excluded and listed. Nothing
loads a model, and the command makes no network calls. Messages name counts, ids and codes only, never transcript text.
"""

import json
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, TypeGuard

import typer

from voiceintake.compare import manifest as mf
from voiceintake.compare import metrics, paths, registry
from voiceintake.compare.aligned import CLASSES, SegmentAlignment, Span
from voiceintake.compare.errors import (
    MANIFEST_INVALID,
    NO_COMPLETE_RECORDINGS,
    RUN_NOT_FOUND,
    RUN_NOT_STARTED,
    SAMPLE_INVALID,
    CompareError,
)
from voiceintake.compare.sample import SampleInvalid, load_sample
from voiceintake.compare.spans import align_recording, find_spans, glossary_terms, write_spans
from voiceintake.config import Settings, get_settings

SCHEMA_VERSION = 1
SPANS_FILE = "spans.jsonl"
METRICS_FILE = "metrics.json"

# Why a recording is left out of the metrics (spec scenario "Partial run").
EXCLUDED_PAIRS_NOT_DONE = "pairs_not_done"
EXCLUDED_HYP_UNREADABLE = "hyp_unreadable"
EXCLUDED_SEGMENTS_DIFFER = "segments_differ"


@dataclass
class MetricsResult:
    """What `execute_metrics` wrote, for the command's summary line."""

    included: list[str]
    excluded: list[dict[str, Any]]
    spans_by_class: dict[str, int]
    spans_path: Path
    metrics_path: Path
    span_total: int = field(init=False)

    def __post_init__(self) -> None:
        self.span_total = sum(self.spans_by_class.values())


def _read_hyp(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    return data if isinstance(data, dict) and isinstance(data.get("segments"), list) else None


def _is_number(value: object) -> TypeGuard[int | float]:
    """A finite int or float (not a bool): NaN or infinity as a bound would write invalid JSON (Copilot, PR 25)."""
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _bounds(hyp: Mapping[str, Any]) -> list[tuple[float, float]] | None:
    """Each segment's (start, end) as numbers, or None when a segment is not an object or a bound is not a number."""
    out: list[tuple[float, float]] = []
    for segment in hyp["segments"]:
        if not isinstance(segment, dict):
            return None
        start, end = segment.get("start"), segment.get("end")
        if not _is_number(start) or not _is_number(end):
            return None
        out.append((float(start), float(end)))
    return out


def _models(manifest: Mapping[str, Any]) -> tuple[list[str], dict[str, str]]:
    """The run's model keys, baseline first, and each key's family (registry for the baseline, manifest otherwise).

    Every key names a folder under `hyp/`, so a key that is not a plain folder name (an edited run.json) is refused
    here, before any caller reads a hypothesis: `manifest_invalid`."""
    base = registry.baseline_entry()
    keys = [base.key]
    families = {base.key: base.family}
    for model in manifest.get("models") or []:
        if isinstance(model, dict) and isinstance(model.get("key"), str) and model["key"] not in families:
            keys.append(model["key"])
            families[model["key"]] = str(model.get("family") or model["key"])
    for key in keys:
        if not key or "\x00" in key or Path(key).name != key or key in {".", ".."}:
            raise CompareError(MANIFEST_INVALID, "run.json names a model key that is not a folder name")
    return keys, families


def _load_run(settings: Settings, run_id: str) -> tuple[Path, list[str], dict[str, Any]]:
    root = paths.comparisons_root(settings.RAW_DATA_DIR)
    if not run_id or Path(run_id).name != run_id or run_id in {".", ".."}:
        raise CompareError(RUN_NOT_FOUND, "the run id is not a run folder name")
    run_dir = paths.checked_run_dir(root, run_id)
    if run_dir is None:
        raise CompareError(RUN_NOT_FOUND, "the run folder is not inside the comparisons directory")
    try:
        sample = load_sample(run_dir / paths.SAMPLE_FILE)
    except SampleInvalid as exc:
        raise CompareError(SAMPLE_INVALID, str(exc)) from None
    if sample.run_id != run_id:
        raise CompareError(SAMPLE_INVALID, f"sample.json names run {sample.run_id}, not the folder {run_id}")
    try:
        manifest = mf.read_manifest(run_dir / paths.MANIFEST_FILE)
    except (OSError, ValueError) as exc:
        raise CompareError(RUN_NOT_STARTED, f"run.json cannot be read: {type(exc).__name__}") from None
    if not manifest or not mf.has_pair_statuses(manifest):
        raise CompareError(RUN_NOT_STARTED, f"{run_id} has no candidate results yet; run `vi compare run {run_id}`")
    if manifest.get("run_id") != run_id:  # a copied run.json would mix in another run's statuses and timings (Copilot)
        raise CompareError(MANIFEST_INVALID, f"run.json names run {manifest.get('run_id')}, not the folder {run_id}")
    return run_dir, [r.recording_id for r in sample.recordings], manifest


def _read_checked_hyp(run_dir: Path, key: str, recording_id: str) -> dict[str, Any] | None:
    """The hypothesis of one pair, None (unreadable) when its path leaves the run's own `hyp/<key>/`."""
    path = paths.checked_hyp_path(run_dir, key, recording_id)
    return None if path is None else _read_hyp(path)


def execute_metrics(settings: Settings, run_id: str) -> MetricsResult:
    """Align, find spans and compute the metrics of one run; writes `spans.jsonl` and `metrics.json`.

    Raises `CompareError` (exit 2), writing nothing, when the run is missing or has not started, or when no recording
    is complete.
    """
    run_dir, recording_ids, manifest = _load_run(settings, run_id)
    keys, families = _models(manifest)
    baseline_key = keys[0]
    pairs: Mapping[str, Mapping[str, Any]] = manifest.get("pairs") or {}

    excluded: list[dict[str, Any]] = []
    recordings: dict[str, tuple[list[SegmentAlignment], list[Span]]] = {}
    terms = glossary_terms()
    for rid in recording_ids:
        not_done = [k for k in keys[1:] if (pairs.get(k) or {}).get(rid, {}).get("status") != mf.DONE]
        if not_done:
            excluded.append({"recording_id": rid, "reason": EXCLUDED_PAIRS_NOT_DONE, "models": not_done})
            continue
        hyps = {k: _read_checked_hyp(run_dir, k, rid) for k in keys}
        unreadable = [k for k, h in hyps.items() if h is None]
        if unreadable:
            excluded.append({"recording_id": rid, "reason": EXCLUDED_HYP_UNREADABLE, "models": unreadable})
            continue
        readable = {k: h for k, h in hyps.items() if h is not None}
        bounds = {k: _bounds(h) for k, h in readable.items()}
        bad = [k for k, b in bounds.items() if b is None]
        if bad:
            excluded.append({"recording_id": rid, "reason": EXCLUDED_HYP_UNREADABLE, "models": bad})
            continue
        differ = [k for k in keys[1:] if bounds[k] != bounds[baseline_key]]  # every model cut at the baseline's bounds
        if differ:
            excluded.append({"recording_id": rid, "reason": EXCLUDED_SEGMENTS_DIFFER, "models": differ})
            continue
        try:
            segments = align_recording(rid, readable, baseline_key)
        except AttributeError, KeyError, TypeError, ValueError:  # a segment that is not a dict or lacks its bounds
            excluded.append({"recording_id": rid, "reason": EXCLUDED_HYP_UNREADABLE, "models": []})
            continue
        recordings[rid] = (segments, find_spans(segments, terms))
    if not recordings:
        raise CompareError(NO_COMPLETE_RECORDINGS, f"no recording of {run_id} has every model done and readable")

    all_spans: list[Span] = []
    contested: dict[str, dict[str, Any]] = {}
    by_class: dict[str, int] = dict.fromkeys(CLASSES, 0)
    for segments, spans in recordings.values():
        for span in spans:
            contested[span.id] = {"contested_for": metrics.span_contested_for(segments[span.segment], span, families)}
            all_spans.append(span)
            by_class[span.span_class] += 1

    computed = metrics.run_metrics(recordings, families, baseline_key, pairs)
    document: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "computed_at": datetime.now(UTC).isoformat(),
        "git_commit": os.environ.get("VI_GIT_COMMIT") or "unknown",
        "baseline_key": baseline_key,
        "models": keys,
        "families": families,
        "thresholds": metrics.THRESHOLDS,
        "recordings_included": list(recordings),
        "recordings_excluded": excluded,
        **computed,
    }
    spans_path, metrics_path = run_dir / SPANS_FILE, run_dir / METRICS_FILE
    write_spans(spans_path, all_spans, contested)
    mf.write_json_atomic(metrics_path, document)
    return MetricsResult(list(recordings), excluded, by_class, spans_path, metrics_path)


def metrics_command(
    run: Annotated[str, typer.Argument(help="The run id (the folder under comparisons/).")],
) -> None:
    """Align the run's hypotheses, find discrepancy spans and write spans.jsonl and the text-free metrics.json."""
    try:
        result = execute_metrics(get_settings(), run)
    except CompareError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from exc
    classes = ", ".join(f"{name} {count}" for name, count in result.spans_by_class.items())
    typer.echo(
        f"metrics {run}: {len(result.included)} recordings ({len(result.excluded)} excluded), "
        f"{result.span_total} spans ({classes})"
    )
    for item in result.excluded:
        typer.echo(f"excluded {item['recording_id']}: {item['reason']}" + "".join(f" {m}" for m in item["models"]))
