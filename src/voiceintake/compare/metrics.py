# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reference-free metrics from the aligned segments and spans (design D9, rows 11, 25, 41, 42).

Pure functions, no file I/O. Counts are summed over recordings and the rates derived from the sums, never averaged.
Nothing here holds transcript text: the output has numbers, model keys, recording ids, segment indices and span ids.
`rapidfuzz` is imported only inside `_distance`, through `importlib`.
"""

import importlib
import math
import statistics
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from voiceintake.compare import manifest as mf
from voiceintake.compare import registry
from voiceintake.compare.align import Column
from voiceintake.compare.aligned import (
    CLASSES,
    CONTEXT_WORDS,
    MERGE_GAP,
    TAGS,
    SegmentAlignment,
    Span,
)
from voiceintake.compare.lexicon import strip_fillers
from voiceintake.compare.pathology import (
    LENGTH_HIGH,
    LENGTH_LOW,
    LOOP_MIN_REPEATS,
    LOOP_NGRAM,
    REPEATED_CHAR_MIN,
    empty_models,
    has_char_run,
    has_ngram_loop,
    length_outliers,
    longest_char_run,
    raw_tokens,
)

NO_SPEECH_THRESHOLD = 0.6
INT8_KEY = registry.BASELINE_KEY
FP32_KEY = registry.FP32_KEY
PATHOLOGY_KINDS = ("empty", "ngram_loop", "char_run", "length_outlier")
DECIMALS = 6

THRESHOLDS: dict[str, Any] = {
    "merge_gap": MERGE_GAP,
    "loop_ngram": LOOP_NGRAM,
    "loop_min_repeats": LOOP_MIN_REPEATS,
    "repeated_char_min": REPEATED_CHAR_MIN,
    "length_low": LENGTH_LOW,
    "length_high": LENGTH_HIGH,
    "no_speech_threshold": NO_SPEECH_THRESHOLD,
    "context_words": CONTEXT_WORDS,
}


@dataclass(frozen=True)
class Majority:
    """The leave-one-out majority of one column; `value` is a normalized token or None (a gap)."""

    value: str | None


def _value(cell: Any) -> str | None:
    return None if cell is None else str(cell.norm)


def column_votes(column: Column, model: str, families: Mapping[str, str]) -> Majority | None:
    """The majority of the other families for `model` in one column, or None when the column is contested.

    A family casts one vote, the common value of its members, and abstains when they differ. A majority needs at least
    two votes and one value over half of the votes cast.
    """
    own = families[model]
    members: dict[str, set[str | None]] = {}
    for key, cell in column.cells.items():
        family = families[key]
        if family != own:
            members.setdefault(family, set()).add(_value(cell))
    votes = [next(iter(values)) for values in members.values() if len(values) == 1]
    if len(votes) < 2:
        return None
    value, count = Counter(votes).most_common(1)[0]
    return Majority(value) if count * 2 > len(votes) else None


def contested_models(column: Column, families: Mapping[str, str]) -> frozenset[str]:
    """The models for which the column has no leave-one-out majority."""
    return frozenset(m for m in column.cells if column_votes(column, m, families) is None)


def span_contested_for(segment: SegmentAlignment, span: Span, families: Mapping[str, str]) -> list[str]:
    """Sorted models for which any column of the span is contested."""
    found: set[str] = set()
    for column in segment.columns[span.first_column : span.last_column + 1]:
        found |= contested_models(column, families)
    return sorted(found)


def _distance(a: list[str], b: list[str]) -> int:
    module: Any = importlib.import_module("rapidfuzz.distance")
    return int(module.Levenshtein.distance(a, b))


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, DECIMALS)


def _rate(num: float, den: float, scale: float = 1.0) -> float | None:
    return None if den == 0 else _round(scale * num / den)


@dataclass
class _Tally:
    """Additive counts of one or more recordings."""

    models: list[str]
    words: Counter[str] = field(default_factory=Counter)
    distance: Counter[tuple[str, str]] = field(default_factory=Counter)
    columns: int = 0
    unanimous: int = 0
    majority: Counter[str] = field(default_factory=Counter)
    disagree: Counter[str] = field(default_factory=Counter)
    contested: Counter[str] = field(default_factory=Counter)
    spans: int = 0
    by_class: Counter[str] = field(default_factory=Counter)
    by_tag: Counter[str] = field(default_factory=Counter)
    differing: int = 0
    pathology: Counter[tuple[str, str]] = field(default_factory=Counter)
    runs: dict[str, Counter[int]] = field(default_factory=dict)
    logprobs: dict[str, list[float]] = field(default_factory=dict)
    no_speech_seen: Counter[str] = field(default_factory=Counter)
    no_speech_over: Counter[str] = field(default_factory=Counter)
    non_finite: Counter[str] = field(default_factory=Counter)
    locations: list[dict[str, Any]] = field(default_factory=list)

    def add(self, other: _Tally) -> None:
        for name in (
            "words", "distance", "majority", "disagree", "contested", "by_class", "by_tag",
            "pathology", "no_speech_seen", "no_speech_over", "non_finite",
        ):  # fmt: skip
            getattr(self, name).update(getattr(other, name))
        self.columns += other.columns
        self.unanimous += other.unanimous
        self.spans += other.spans
        self.differing += other.differing
        for model, counter in other.runs.items():
            self.runs.setdefault(model, Counter()).update(counter)
        for model, values in other.logprobs.items():
            self.logprobs.setdefault(model, []).extend(values)
        self.locations.extend(other.locations)


def _tally(segments: Sequence[SegmentAlignment], spans: Sequence[Span], families: Mapping[str, str]) -> _Tally:
    models = list(segments[0].text) if segments else list(families)
    t = _Tally(models)
    t.runs = {m: Counter() for m in models}
    t.logprobs = {m: [] for m in models}
    for seg in segments:
        counts = {m: len(seg.tokens[m]) for m in models}
        t.words.update(counts)
        for ref in models:
            ref_tokens = [x.norm for x in seg.tokens[ref]]
            for hyp in models:
                if hyp != ref:
                    t.distance[(ref, hyp)] += _distance(ref_tokens, [x.norm for x in seg.tokens[hyp]])
        for column in seg.columns:
            t.columns += 1
            values = {_value(c) for c in column.cells.values()}
            t.unanimous += len(values) == 1
            for m in models:
                majority = column_votes(column, m, families)
                if majority is None:
                    t.contested[m] += 1
                else:
                    t.majority[m] += 1
                    t.disagree[m] += _value(column.cells[m]) != majority.value
        empty = empty_models(counts)
        flags = {
            "empty": empty,
            "ngram_loop": {m for m in models if has_ngram_loop(raw_tokens(seg.text[m]))},
            "char_run": {m for m in models if has_char_run(seg.text[m])},
            # an empty segment is flagged once, as `empty`, not again as too short
            "length_outlier": length_outliers(counts) - empty,
        }
        for kind, flagged in flags.items():
            for m in models:
                if m in flagged:
                    t.pathology[(m, kind)] += 1
                    t.locations.append(
                        {"recording_id": seg.recording_id, "segment": seg.segment, "model": m, "kind": kind}
                    )
        for m in models:
            t.runs[m][longest_char_run(seg.text[m])] += 1
            lp, ns = seg.avg_logprob.get(m), seg.no_speech_prob.get(m)
            if lp is not None and math.isfinite(lp):
                t.logprobs[m].append(lp)
            elif lp is not None:  # faster-whisper can report -inf; a mean over it is meaningless (and NaN is not JSON)
                t.non_finite[m] += 1
            if ns is not None:
                t.no_speech_seen[m] += 1
                t.no_speech_over[m] += ns > NO_SPEECH_THRESHOLD
    for span in spans:
        t.spans += 1
        t.by_class[span.span_class] += 1
        for tag in span.tags:
            t.by_tag[tag] += 1
        # normalized text without fillers: casing, punctuation and fillers do not count (design row 54)
        t.differing += strip_fillers(span.norm.get(INT8_KEY, ())) != strip_fillers(span.norm.get(FP32_KEY, ()))
    return t


def _confidence(t: _Tally) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for m in t.models:
        values = t.logprobs[m]
        if not values and not t.no_speech_seen[m] and not t.non_finite[m]:
            continue
        p10 = None
        if len(values) == 1:
            p10 = values[0]
        elif values:
            p10 = statistics.quantiles(values, n=10, method="inclusive")[0]  # never outside the values seen
        out[m] = {
            "segments": len(values),
            "mean_avg_logprob": _round(statistics.fmean(values)) if values else None,
            "p10_avg_logprob": _round(p10),
            "non_finite_avg_logprob": t.non_finite[m],
            "no_speech_over_0_6": t.no_speech_over[m],
        }
    return out


def _block(t: _Tally, baseline_key: str) -> dict[str, Any]:
    models = t.models
    block: dict[str, Any] = {"words": {m: t.words[m] for m in models}}
    block["pairwise_wer"] = {
        ref: {hyp: _rate(t.distance[(ref, hyp)], t.words[ref]) for hyp in models if hyp != ref} for ref in models
    }
    block["unanimity"] = {"columns": t.columns, "unanimous": t.unanimous, "rate": _rate(t.unanimous, t.columns)}
    block["loo_majority"] = {
        m: {
            "majority_columns": t.majority[m],
            "disagreements": t.disagree[m],
            "per_100": _rate(t.disagree[m], t.majority[m], 100),
            "contested_columns": t.contested[m],
        }
        for m in models
    }
    if INT8_KEY in models and FP32_KEY in models:
        block["quantization"] = {
            "wer_fp32_vs_int8": _rate(t.distance[(INT8_KEY, FP32_KEY)], t.words[INT8_KEY]),
            "wer_int8_vs_fp32": _rate(t.distance[(FP32_KEY, INT8_KEY)], t.words[FP32_KEY]),
            "spans_differing": t.differing,
        }
    base_words = t.words[baseline_key]
    block["spans"] = {
        "total": t.spans,
        "by_class": {c: t.by_class[c] for c in CLASSES},
        "by_tag": {g: t.by_tag[g] for g in TAGS},
        "per_1000_baseline_words": {c: _rate(t.by_class[c], base_words, 1000) for c in CLASSES},
    }
    block["pathology"] = {
        m: {
            **{k: t.pathology[(m, k)] for k in PATHOLOGY_KINDS},
            "total": sum(t.pathology[(m, k)] for k in PATHOLOGY_KINDS),
        }
        for m in models
    }
    block["char_run_distribution"] = {m: {str(n): c for n, c in sorted(t.runs[m].items())} for m in models}
    block["confidence"] = _confidence(t)
    return block


def recording_metrics(
    segments: Sequence[SegmentAlignment],
    spans: Sequence[Span],
    families: Mapping[str, str],
    baseline_key: str,
) -> dict[str, Any]:
    """The metrics block of one recording."""
    return _block(_tally(segments, spans, families), baseline_key)


_RUNTIME_FIELDS = ("processing_s", "audio_s", "peak_rss_mb")


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _runtime(
    pairs: Mapping[str, Mapping[str, Mapping[str, Any]]], recording_ids: Sequence[str]
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for model, by_recording in pairs.items():
        done = [
            p
            for r in recording_ids
            if (p := by_recording.get(r)) is not None
            and p.get("status") == mf.DONE
            and all(_is_number(p.get(k)) for k in _RUNTIME_FIELDS)  # an older or hand-edited pair is left out
        ]
        if not done:
            continue
        audio = sum(p["audio_s"] for p in done)
        out[model] = {
            "rtf": _rate(sum(p["processing_s"] for p in done), audio),
            "peak_rss_mb": _round(max(p["peak_rss_mb"] for p in done)),
            "truncated_cuts": sum(len(p.get("truncated_cuts") or []) for p in done),
        }
    return out


def run_metrics(
    recordings: Mapping[str, tuple[Sequence[SegmentAlignment], Sequence[Span]]],
    families: Mapping[str, str],
    baseline_key: str,
    pairs: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> dict[str, Any]:
    """Overall and per-recording blocks, run-level runtime and every pathology location."""
    tallies = {rid: _tally(segs, spans, families) for rid, (segs, spans) in recordings.items()}
    total = _Tally(next((t.models for t in tallies.values()), list(families)))
    total.runs = {m: Counter() for m in total.models}
    total.logprobs = {m: [] for m in total.models}
    for t in tallies.values():
        total.add(t)
    locations = sorted(total.locations, key=lambda x: (x["recording_id"], x["segment"], x["model"], x["kind"]))
    return {
        "overall": _block(total, baseline_key),
        "per_recording": {rid: _block(t, baseline_key) for rid, t in tallies.items()},
        "runtime": _runtime(pairs, list(recordings)),
        "pathology_locations": locations,
    }
