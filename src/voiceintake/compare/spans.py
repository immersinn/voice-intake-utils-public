# SPDX-License-Identifier: AGPL-3.0-or-later
"""Discrepancy spans: align a recording's hypotheses, find the disagreeing runs, class and tag them (design D6, D7, D8).

`align_recording` builds the `SegmentAlignment` list, `find_spans` turns it into `Span`s, `write_spans` writes
`spans.jsonl`. Span text is review material and lives only in that file; nothing here logs it (ADR-0016).
"""

import json
import os
import re
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from voiceintake.compare.align import Column, align_segment, column_agrees
from voiceintake.compare.aligned import (
    CLASS_FILLER,
    CLASS_FORMATTING,
    CLASS_MATERIAL,
    CLASS_MINOR,
    CONTEXT_WORDS,
    MERGE_GAP,
    TAG_DOMAIN_TERM,
    TAG_HALLUCINATION_SUSPECT,
    SegmentAlignment,
    Span,
)
from voiceintake.compare.lexicon import FUNCTION_WORDS, glossary_match, load_glossary, strip_fillers
from voiceintake.compare.normalize import NormToken, RawWord, normalize_text, normalize_words, raw_words

# A normalized token that is a number (digits with an optional decimal point, comma or percent sign).
_NUMERIC = re.compile(r"[\d.,%]*\d[\d.,%]*")


def _optional_float(value: Any) -> float | None:
    return None if value is None else float(value)


def align_recording(
    recording_id: str, hyps: Mapping[str, Mapping[str, Any]], baseline_key: str
) -> list[SegmentAlignment]:
    """One `SegmentAlignment` per shared segment; keys are the baseline first, then the others in the order given.

    Raises ValueError (message without text) when the baseline is missing or the models' segment counts differ.
    """
    if baseline_key not in hyps:
        raise ValueError("baseline key is not among the hypotheses")
    keys = [baseline_key] + [k for k in hyps if k != baseline_key]
    segments = {k: list(hyps[k]["segments"]) for k in keys}
    count = len(segments[baseline_key])
    if any(len(segments[k]) != count for k in keys):
        raise ValueError("the models' segment counts differ")
    out: list[SegmentAlignment] = []
    for index, base in enumerate(segments[baseline_key]):
        raw = {k: tuple(raw_words(segments[k][index])) for k in keys}
        tokens = {k: tuple(normalize_words(raw[k])) for k in keys}
        out.append(
            SegmentAlignment(
                recording_id=recording_id,
                segment=index,
                start=float(base["start"]),
                end=float(base["end"]),
                text={k: str(segments[k][index].get("text") or "") for k in keys},
                raw=raw,
                tokens=tokens,
                columns=tuple(align_segment(tokens, baseline_key)),
                avg_logprob={k: _optional_float(segments[k][index].get("avg_logprob")) for k in keys},
                no_speech_prob={k: _optional_float(segments[k][index].get("no_speech_prob")) for k in keys},
            )
        )
    return out


def glossary_terms() -> tuple[str, ...]:
    """The glossary terms normalized for matching: empty results dropped, duplicates removed, order kept."""
    seen: dict[str, None] = {}
    for term in load_glossary():
        normalized = normalize_text(term).strip()
        if normalized:
            seen.setdefault(normalized)
    return tuple(seen)


def _runs(columns: Sequence[Column]) -> list[tuple[int, int]]:
    """Inclusive column ranges of the disagreeing runs, merging runs at most MERGE_GAP unanimous columns apart."""
    runs: list[tuple[int, int]] = []
    for index, column in enumerate(columns):
        if column_agrees(column):
            continue
        if runs and index - runs[-1][1] - 1 <= MERGE_GAP:
            runs[-1] = (runs[-1][0], index)
        else:
            runs.append((index, index))
    return runs


def _one_edit_function_words(a: Sequence[str], b: Sequence[str]) -> bool:
    """True when the sequences are equal or differ by one token edit that involves only function words."""
    prefix = 0
    while prefix < min(len(a), len(b)) and a[prefix] == b[prefix]:
        prefix += 1
    suffix = 0
    while suffix < min(len(a), len(b)) - prefix and a[len(a) - 1 - suffix] == b[len(b) - 1 - suffix]:
        suffix += 1
    mid_a = a[prefix : len(a) - suffix]
    mid_b = b[prefix : len(b) - suffix]
    if len(mid_a) > 1 or len(mid_b) > 1:
        return False
    return all(token in FUNCTION_WORDS for token in (*mid_a, *mid_b))


def _is_numeric(token: str) -> bool:
    return bool(_NUMERIC.fullmatch(token))


def _number_widened(segment: SegmentAlignment, first: int, last: int) -> tuple[int, int]:
    """The span's columns plus the neighbouring columns that hold a number in some model.

    The normalizer turns `hundred` into `100` on its own, so `one hundred` against `100` leaves a span of just `one`;
    the formatting check compares the whole numeric expression (Copilot round 2 on PR 25, design row 56).
    """

    def numeric(index: int) -> bool:
        return any(c is not None and _is_numeric(c.norm) for c in segment.columns[index].cells.values())

    while first > 0 and numeric(first - 1):
        first -= 1
    while last + 1 < len(segment.columns) and numeric(last + 1):
        last += 1
    return first, last


def _texts(segment: SegmentAlignment, first: int, last: int) -> dict[str, list[NormToken]]:
    cells: dict[str, list[NormToken]] = {k: [] for k in segment.raw}
    for column in segment.columns[first : last + 1]:
        for k, token in column.cells.items():
            if token is not None:
                cells[k].append(token)
    return cells


def _raw_text(segment: SegmentAlignment, key: str, tokens: Sequence[NormToken]) -> str:
    if not tokens:
        return ""
    low, high = min(t.raw_index for t in tokens), max(t.raw_index for t in tokens)
    return " ".join(w.text for w in segment.raw[key][low : high + 1])


def _classify(segment: SegmentAlignment, norm: Mapping[str, tuple[str, ...]], format_texts: Mapping[str, str]) -> str:
    keys = list(norm)
    formatted = {normalize_text(format_texts[k]) for k in keys}
    if len(formatted) == 1 and next(iter(formatted)):
        return CLASS_FORMATTING
    if len({strip_fillers(norm[k]) for k in keys}) == 1:
        return CLASS_FILLER
    has_tokens = [bool(segment.tokens[k]) for k in keys]
    if any(has_tokens) and not all(has_tokens):
        return CLASS_MATERIAL
    for i, first in enumerate(keys):
        for second in keys[i + 1 :]:
            if not _one_edit_function_words(norm[first], norm[second]):
                return CLASS_MATERIAL
    return CLASS_MINOR


def find_spans(segments: Sequence[SegmentAlignment], glossary_terms: Sequence[str]) -> list[Span]:
    """The discrepancy spans of one recording, segments in order. Deterministic."""
    if not segments:
        return []
    keys = list(segments[0].raw)
    flat: dict[str, list[str]] = {k: [] for k in keys}
    offsets: list[dict[str, int]] = []
    for segment in segments:
        offsets.append({k: len(flat[k]) for k in keys})
        for k in keys:
            flat[k].extend(w.text for w in segment.raw[k])

    spans: list[Span] = []
    for segment, offset in zip(segments, offsets, strict=True):
        for n, (first, last) in enumerate(_runs(segment.columns)):
            spans.append(_build_span(segment, offset, flat, n, first, last, glossary_terms))
    return spans


def _build_span(
    segment: SegmentAlignment,
    offset: Mapping[str, int],
    flat: Mapping[str, Sequence[str]],
    n: int,
    first: int,
    last: int,
    glossary: Sequence[str],
) -> Span:
    keys = list(segment.raw)
    columns = segment.columns[first : last + 1]
    cells: dict[str, list[NormToken]] = {k: [] for k in keys}
    for column in columns:
        for k in keys:
            token = column.cells[k]
            if token is not None:
                cells[k].append(token)
    norm = {k: tuple(t.norm for t in cells[k]) for k in keys}

    texts: dict[str, str] = {}
    used: list[RawWord] = []
    bounds: dict[str, tuple[int, int]] = {}
    for k in keys:
        if cells[k]:
            low = min(t.raw_index for t in cells[k])
            high = max(t.raw_index for t in cells[k])
            bounds[k] = (low, high)
            words = segment.raw[k][low : high + 1]
            texts[k] = " ".join(w.text for w in words)
            used.extend(words)
        else:
            texts[k] = ""

    starts = [w.start for w in used if w.start is not None]
    ends = [w.end for w in used if w.end is not None]
    start = min(starts) if starts else segment.start
    end = max(ends) if ends else segment.end

    wide_first, wide_last = _number_widened(segment, first, last)
    wide = _texts(segment, wide_first, wide_last)
    format_texts = {k: _raw_text(segment, k, wide[k]) for k in keys}
    span_class = _classify(segment, norm, format_texts)
    tags: list[str] = []
    if any(glossary_match(norm[k], glossary) for k in keys):
        tags.append(TAG_DOMAIN_TERM)
    # a lone filler or formatting difference is auto-resolved, not a suspected hallucination (design rows 51 and 56)
    if sum(1 for k in keys if norm[k]) == 1 and span_class not in (CLASS_FILLER, CLASS_FORMATTING):
        tags.append(TAG_HALLUCINATION_SUSPECT)

    context: dict[str, tuple[str, str]] = {}
    for k in keys:
        if k in bounds:
            low_pos = offset[k] + bounds[k][0]
            high_pos = offset[k] + bounds[k][1] + 1
        else:  # only gaps: sit just after this model's last token before the span, or at the segment start
            earlier = [t.raw_index for column in segment.columns[:first] if (t := column.cells[k]) is not None]
            low_pos = high_pos = offset[k] + (max(earlier) + 1 if earlier else 0)
        context[k] = (
            " ".join(flat[k][max(0, low_pos - CONTEXT_WORDS) : low_pos]),
            " ".join(flat[k][high_pos : high_pos + CONTEXT_WORDS]),
        )

    return Span(
        id=f"{segment.recording_id}:{segment.segment}:{n}",
        recording_id=segment.recording_id,
        segment=segment.segment,
        n=n,
        first_column=first,
        last_column=last,
        start=start,
        end=end,
        span_class=span_class,
        tags=tuple(sorted(tags)),
        texts=texts,
        norm=norm,
        context=context,
    )


def span_record(span: Span) -> dict[str, Any]:
    """The JSON-ready record of a span, keys in a fixed order."""
    return {
        "id": span.id,
        "recording_id": span.recording_id,
        "segment": span.segment,
        "n": span.n,
        "columns": [span.first_column, span.last_column],
        "start": span.start,
        "end": span.end,
        "class": span.span_class,
        "tags": list(span.tags),
        "texts": dict(span.texts),
        "norm": {k: " ".join(v) for k, v in span.norm.items()},
        "context": {k: {"before": before, "after": after} for k, (before, after) in span.context.items()},
    }


def write_spans(path: Path, spans: Iterable[Span], extra: Mapping[str, Mapping[str, Any]] | None = None) -> int:
    """Write one JSON line per span to a temp file in the same folder, then rename it over `path`. Returns the count.

    `extra` maps a span id to fields appended to its record (the metrics step adds `contested_for`).
    """
    count = 0
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            for span in spans:
                record = {**span_record(span), **((extra or {}).get(span.id) or {})}
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=False) + "\n")
                count += 1
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return count
