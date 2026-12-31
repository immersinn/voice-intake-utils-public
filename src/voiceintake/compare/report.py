# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare report RUN [--aggregate-only]` (tasks 8.1, 8.2; design D3, D11, D16, rows 12, 74, 82 to 86).

Reads `metrics.json`, `spans.jsonl` and `verdicts.jsonl` (the core inputs; never `key.json`), `tags-summary.json`
(with `tags.jsonl`) and `signals.json`, and writes one Markdown file, whole and atomically: `report.md`, or with
`--aggregate-only` `report-aggregate.md`. The aggregate holds no text at all; `report.md` holds transcript text only in
its appendix ("Spans that decided it"), in fenced blocks.

A core input that is missing, unreadable, for another run or inconsistent with the others refuses the command (exit 2,
nothing written) with the file and the command to run again. So does a graded span without a verdict. A verdict's
`span_sha256` (written by `apply-review`) must equal the fingerprint of the span with its id in `spans.jsonl`, else
`verdicts_invalid` names each recording and span ("the spans changed since the review"); a verdict without the field
is read unchecked and its recording counted in the header note. A problem with
`tags-summary.json` or `signals.json` gives a one-line note in its section instead. Messages and errors hold ids,
counts, codes and model keys, never text (ADR-0016). Imports numpy only; no `compare`-extra library.

Decision rule: rank by the meaning error rate rounded half-up to one decimal, then the minor rate rounded the same way,
then the pathology total, then the baseline, then the lower real-time factor (a model without one after those with one).
"""

import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Annotated, Any

import numpy as np
import typer

from voiceintake.compare import manifest as mf
from voiceintake.compare.adjudicate import (
    SEVERITY_MINOR,
    SOURCE_AGENT_DEFAULT,
    SOURCE_USER,
    STATUS_RESOLVED,
    STATUS_UNRESOLVED,
    VERDICTS_FILE,
)
from voiceintake.compare.aligned import (
    CLASS_FILLER,
    CLASS_FORMATTING,
    CLASS_MATERIAL,
    CLASS_MINOR,
    CLASSES,
    TAG_DOMAIN_TERM,
    TAGS,
)
from voiceintake.compare.errors import REVIEW_INCOMPLETE, SPANS_MISSING, VERDICTS_INVALID, CompareError
from voiceintake.compare.evaluate import METRICS_FILE, SPANS_FILE, _load_run, _models
from voiceintake.compare.metrics import FP32_KEY, INT8_KEY, PATHOLOGY_KINDS
from voiceintake.compare.review import span_fingerprint
from voiceintake.config import Settings, get_settings

_SHA256_RE = re.compile(r"[0-9a-f]{64}")

REPORT_FILE = "report.md"
AGGREGATE_FILE = "report-aggregate.md"
TAGS_FILE = "tags.jsonl"
TAGS_SUMMARY_FILE = "tags-summary.json"
SIGNALS_FILE = "signals.json"

BOOTSTRAP_RESAMPLES = 10_000
INTERVAL_PERCENTILES = (2.5, 97.5)
SEVERITY_MEANING = "meaning"
SEVERITIES = (SEVERITY_MEANING, SEVERITY_MINOR)
STATUSES = (STATUS_RESOLVED, STATUS_UNRESOLVED)
SOURCES = (SOURCE_AGENT_DEFAULT, SOURCE_USER)
GRADED_CLASSES = (CLASS_MINOR, CLASS_MATERIAL)
TAG_SCHEMAS = (1, 2)
SIGNALS_SCHEMA = 1
BUCKETS = ("high", "low", "new")
METHODS = ("single", "bulk")
TAGS_PER_COLUMN = ("recordings", "agreement_rate", "differs_from_baseline", "mean_target_confidence")
NOISE_NOTE = "within the tagger's noise"
NOISE_DECIMALS = 9  # agreement rates and the floor are compared at this precision, not as raw floats
NA = "n/a"
PER_MILLE = 1000


class _Invalid(Exception):
    """A value of an input file that the report cannot use; the message names the field, never its content."""


# ----------------------------------------------------------------------------------------------------------------
# Field checks (raise `_Invalid`)


def _is_num(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _num(value: Any, where: str) -> float:
    if not _is_num(value):
        raise _Invalid(f"{where} is missing or not a finite number")
    return float(value)


def _opt_at(obj: Mapping[str, Any], key: str, where: str) -> float | None:
    """The number at `obj[key]`; an explicit null is allowed, an absent key is not."""
    if key not in obj:
        raise _Invalid(f"{where} is missing")
    value = obj[key]
    return None if value is None else _num(value, where)


def _nullable_at(obj: Mapping[str, Any], key: str, where: str) -> Any:
    """`obj[key]`, which may be an explicit null but not absent."""
    if key not in obj:
        raise _Invalid(f"{where} is missing")
    return obj[key]


def _count(value: Any, where: str) -> int:
    if type(value) is not int or value < 0:
        raise _Invalid(f"{where} is missing or not a count")
    return value


def _str(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise _Invalid(f"{where} is missing or not a string")
    return value


def _obj(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _Invalid(f"{where} is missing or not an object")
    return value


def _list(value: Any, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise _Invalid(f"{where} is missing or not a list")
    return value


def _str_list(value: Any, where: str) -> list[str]:
    items = _list(value, where)
    if not all(isinstance(i, str) for i in items):
        raise _Invalid(f"{where} holds a value that is not a string")
    return items


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        raise _Invalid(f"cannot be read ({type(exc).__name__})") from None


# ----------------------------------------------------------------------------------------------------------------
# Core inputs


@dataclass(frozen=True)
class _Core:
    run_id: str
    models: list[str]
    baseline: str
    families: dict[str, str]
    included: list[str]
    excluded: list[dict[str, Any]]
    overall: dict[str, Any]
    words: dict[str, int]
    rec_words: dict[str, dict[str, int]]
    runtime: dict[str, dict[str, Any]]
    spans: list[dict[str, Any]]
    verdicts: list[dict[str, Any]]
    unchecked: int = 0  # recordings with a verdict that carries no `span_sha256` (checked against nothing)


def _fail_metrics(run_id: str, file: str, why: str) -> CompareError:
    return CompareError(SPANS_MISSING, f"{file} {why}; run `vi compare metrics {run_id}` again")


def _fail_verdicts(run_id: str, why: str) -> CompareError:
    return CompareError(VERDICTS_INVALID, f"{VERDICTS_FILE} {why}; run `vi compare apply-review {run_id}` again")


def _check_overall(overall: dict[str, Any], models: list[str]) -> None:
    words = _obj(overall.get("words"), "overall.words")
    for m in models:
        _count(words.get(m), f"overall.words.{m}")
    pairwise = _obj(overall.get("pairwise_wer"), "overall.pairwise_wer")
    for m in models:
        row = _obj(pairwise.get(m), f"overall.pairwise_wer.{m}")
        for m2 in models:
            if m2 != m:
                _opt_at(row, m2, f"overall.pairwise_wer.{m}.{m2}")
    unanimity = _obj(overall.get("unanimity"), "overall.unanimity")
    _count(unanimity.get("columns"), "overall.unanimity.columns")
    _count(unanimity.get("unanimous"), "overall.unanimity.unanimous")
    _opt_at(unanimity, "rate", "overall.unanimity.rate")
    loo = _obj(overall.get("loo_majority"), "overall.loo_majority")
    for m in models:
        entry = _obj(loo.get(m), f"overall.loo_majority.{m}")
        for name in ("majority_columns", "disagreements", "contested_columns"):
            _count(entry.get(name), f"overall.loo_majority.{m}.{name}")
        _opt_at(entry, "per_100", f"overall.loo_majority.{m}.per_100")
    if INT8_KEY in models and FP32_KEY in models:
        quant = _obj(overall.get("quantization"), "overall.quantization")
        for name in ("wer_fp32_vs_int8", "wer_int8_vs_fp32"):
            _opt_at(quant, name, f"overall.quantization.{name}")
        _count(quant.get("spans_differing"), "overall.quantization.spans_differing")
    spans = _obj(overall.get("spans"), "overall.spans")
    _count(spans.get("total"), "overall.spans.total")
    for group, names in (("by_class", CLASSES), ("by_tag", TAGS)):
        block = _obj(spans.get(group), f"overall.spans.{group}")
        for name in names:
            _count(block.get(name), f"overall.spans.{group}.{name}")
    per_1000 = _obj(spans.get("per_1000_baseline_words"), "overall.spans.per_1000_baseline_words")
    for name in CLASSES:
        _opt_at(per_1000, name, f"overall.spans.per_1000_baseline_words.{name}")
    pathology = _obj(overall.get("pathology"), "overall.pathology")
    for m in models:
        entry = _obj(pathology.get(m), f"overall.pathology.{m}")
        for name in (*PATHOLOGY_KINDS, "total"):
            _count(entry.get(name), f"overall.pathology.{m}.{name}")
    confidence = _obj(overall.get("confidence"), "overall.confidence")
    for m, entry in confidence.items():
        entry = _obj(entry, f"overall.confidence.{m}")
        for name in ("segments", "non_finite_avg_logprob", "no_speech_over_0_6"):
            _count(entry.get(name), f"overall.confidence.{m}.{name}")
        for name in ("mean_avg_logprob", "p10_avg_logprob"):
            _opt_at(entry, name, f"overall.confidence.{m}.{name}")


def _check_metrics(doc: Any, run_id: str, models: list[str], known: set[str]) -> _Core:
    doc = _obj(doc, "the document")
    if doc.get("run_id") != run_id:
        raise _Invalid("is for another run")
    if doc.get("models") != models:
        raise _Invalid("lists other models than the run")
    baseline = _str(doc.get("baseline_key"), "baseline_key")
    if baseline != models[0]:
        raise _Invalid("names another baseline than the run")
    families = _obj(doc.get("families"), "families")
    fam = {m: _str(families.get(m), f"families.{m}") for m in models}
    included = _str_list(doc.get("recordings_included"), "recordings_included")
    if not included or len(set(included)) != len(included) or not set(included) <= known:
        raise _Invalid("lists no recording, a repeated one or one that is not in the sample")
    excluded = []
    for item in _list(doc.get("recordings_excluded"), "recordings_excluded"):
        item = _obj(item, "recordings_excluded entry")
        excluded.append(
            {
                "recording_id": _str(item.get("recording_id"), "recordings_excluded.recording_id"),
                "reason": _str(item.get("reason"), "recordings_excluded.reason"),
                "models": _str_list(item.get("models"), "recordings_excluded.models"),
            }
        )
    overall = _obj(doc.get("overall"), "overall")
    _check_overall(overall, models)
    words = {m: _count(overall["words"][m], f"overall.words.{m}") for m in models}
    per_recording = _obj(doc.get("per_recording"), "per_recording")
    rec_words: dict[str, dict[str, int]] = {}
    for rid in included:
        block = _obj(_obj(per_recording.get(rid), f"per_recording.{rid}").get("words"), f"per_recording.{rid}.words")
        rec_words[rid] = {m: _count(block.get(m), f"per_recording.{rid}.words.{m}") for m in models}
    runtime = _obj(doc.get("runtime"), "runtime")
    for m, entry in runtime.items():
        entry = _obj(entry, f"runtime.{m}")
        _opt_at(entry, "rtf", f"runtime.{m}.rtf")
        _num(entry.get("peak_rss_mb"), f"runtime.{m}.peak_rss_mb")
        _count(entry.get("truncated_cuts"), f"runtime.{m}.truncated_cuts")
    return _Core(run_id, models, baseline, fam, included, excluded, overall, words, rec_words, runtime, [], [])


def _check_span(record: Any, line: int, core: _Core) -> dict[str, Any]:
    where = f"line {line}"
    rec = _obj(record, where)
    _str(rec.get("id"), f"{where} id")
    if _str(rec.get("recording_id"), f"{where} recording_id") not in core.rec_words:
        raise _Invalid(f"{where} is for a recording that is not in recordings_included")
    _count(rec.get("segment"), f"{where} segment")
    for name in ("start", "end"):
        _num(rec.get(name), f"{where} {name}")
    if rec.get("class") not in CLASSES:
        raise _Invalid(f"{where} has an unknown class")
    _str_list(rec.get("tags"), f"{where} tags")
    texts = _obj(rec.get("texts"), f"{where} texts")
    if not all(isinstance(v, str) for v in texts.values()):
        raise _Invalid(f"{where} texts holds a value that is not a string")
    if not set(_str_list(rec.get("contested_for"), f"{where} contested_for")) <= set(core.models):
        raise _Invalid(f"{where} contested_for names a model that is not in the run")
    return rec


def _load_spans(run_dir: Path, core: _Core) -> list[dict[str, Any]]:
    try:
        lines = mf.jsonl_lines((run_dir / SPANS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _Invalid(f"cannot be read ({type(exc).__name__})") from None
    spans: list[dict[str, Any]] = []
    seen: set[str] = set()
    for number, line in enumerate(lines, start=1):
        try:
            record = json.loads(line)
        except ValueError:
            raise _Invalid(f"line {number} is not JSON") from None
        record = _check_span(record, number, core)
        if record["id"] in seen:
            raise _Invalid(f"line {number} repeats a span id")
        seen.add(record["id"])
        spans.append(record)
    counted = Counter(s["class"] for s in spans)
    declared = core.overall["spans"]["by_class"]
    if any(counted[c] != declared[c] for c in CLASSES):
        raise _Invalid(f"holds other span counts per class than {METRICS_FILE}")
    return spans


def _check_verdict(item: Any, line: int, models: set[str], graded: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    where = f"line {line}"
    verdict = _obj(item, where)
    span = graded.get(_str(verdict.get("span_id"), f"{where} span_id"))
    if span is None:
        raise _Invalid(f"{where} is for a span that is not a graded span of {SPANS_FILE}")
    if verdict.get("recording_id") != span["recording_id"] or verdict.get("class") != span["class"]:
        raise _Invalid(f"{where} names another recording or class than its span")
    for name, allowed in (("status", STATUSES), ("severity", SEVERITIES), ("source", SOURCES)):
        if verdict.get(name) not in allowed:
            raise _Invalid(f"{where} has an unknown {name}")
    for name in ("correct_models", "agent_grade"):
        if not set(_str_list(verdict.get(name), f"{where} {name}")) <= models:
            raise _Invalid(f"{where} {name} names a model that is not in the run")
    if verdict.get("correct_text") is not None and not isinstance(verdict["correct_text"], str):
        raise _Invalid(f"{where} correct_text is not a string")
    return verdict


def _check_fingerprints(items: Sequence[Any], core: _Core) -> None:
    """Refuse a verdict whose `span_sha256` is malformed or is not the fingerprint of its span now (the spans changed
    since the review). Runs before the other verdict checks, so a changed span gets this advice. A verdict without the
    field is read unchecked."""
    by_id = {s["id"]: s for s in core.spans}
    problems: list[str] = []
    for item in items:
        if not isinstance(item, dict) or "span_sha256" not in item:
            continue
        span_id = item.get("span_id")
        span = (
            by_id.get(span_id) if isinstance(span_id, str) else None
        )  # a list or dict id is the later checks' finding
        if span is None:
            continue  # a verdict for no span of the run is the later checks' finding
        sha = item["span_sha256"]
        if not (isinstance(sha, str) and _SHA256_RE.fullmatch(sha)) or sha != span_fingerprint(span):
            problems.append(f"recording {span['recording_id']} span {span['id']}")
    if problems:
        raise CompareError(
            VERDICTS_INVALID,
            f"{VERDICTS_FILE} is for other spans than {SPANS_FILE} holds: {len(problems)} spans changed since the "
            f"review; run `vi compare review-files {core.run_id} --force`, answer again, and "
            f"`vi compare apply-review {core.run_id}`; nothing written\n" + "\n".join(problems),
        )


def _load_verdicts(run_dir: Path, core: _Core) -> list[dict[str, Any]]:
    graded = {s["id"]: s for s in core.spans if s["class"] in GRADED_CLASSES}
    path = run_dir / VERDICTS_FILE
    if not path.exists():
        lines: list[str] = []
        if graded:
            raise _incomplete(core.run_id, graded, set(), why=f"{VERDICTS_FILE} is missing and ")
    else:
        try:
            lines = mf.jsonl_lines(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise _Invalid(f"cannot be read ({type(exc).__name__})") from None
    items: list[Any] = []
    for number, line in enumerate(lines, start=1):
        try:
            items.append(json.loads(line))
        except ValueError:
            raise _Invalid(f"line {number} is not JSON") from None
    _check_fingerprints(items, core)
    verdicts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for number, item in enumerate(items, start=1):
        verdict = _check_verdict(item, number, set(core.models), graded)
        if verdict["span_id"] in seen:
            raise _Invalid(f"line {number} repeats a span id")
        seen.add(verdict["span_id"])
        verdicts.append(verdict)
    if any(sid not in seen for sid in graded):
        raise _incomplete(core.run_id, graded, seen)
    return verdicts


def _incomplete(run_id: str, graded: Mapping[str, Mapping[str, Any]], seen: set[str], *, why: str = "") -> CompareError:
    """`review_incomplete`: the graded spans without a verdict, and the recordings still to review."""
    open_recordings = sorted({s["recording_id"] for sid, s in graded.items() if sid not in seen})
    return CompareError(
        REVIEW_INCOMPLETE,
        f"{why}{len(graded) - len(seen)} graded spans have no verdict, in {len(open_recordings)} recordings: "
        + ", ".join(open_recordings)
        + f"; answer their review files, then run `vi compare apply-review {run_id}`",
    )


def _load_core(run_dir: Path, run_id: str, manifest: Mapping[str, Any], recording_ids: Sequence[str]) -> _Core:
    models, _families = _models(dict(manifest))
    try:
        core = _check_metrics(_read_json(run_dir / METRICS_FILE), run_id, models, set(recording_ids))
    except _Invalid as exc:
        raise _fail_metrics(run_id, METRICS_FILE, str(exc)) from None
    try:
        spans = _load_spans(run_dir, core)
    except _Invalid as exc:
        raise _fail_metrics(run_id, SPANS_FILE, str(exc)) from None
    core = replace(core, spans=spans)
    try:
        verdicts = _load_verdicts(run_dir, core)
    except _Invalid as exc:
        raise _fail_verdicts(run_id, str(exc)) from None
    core = replace(core, verdicts=verdicts)
    unchecked = {v["recording_id"] for v in verdicts if "span_sha256" not in v}
    return replace(core, unchecked=len(unchecked))


# ----------------------------------------------------------------------------------------------------------------
# Scores, decision rule and bootstrap


def round_half_up(value: float | None) -> Decimal:
    """`value` rounded half-up to one decimal, from the float's repr; None (no rate) sorts after every number."""
    if value is None:
        return Decimal("Infinity")
    return Decimal(repr(float(value))).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def rank_models(
    models: Sequence[str],
    baseline: str,
    meaning: Mapping[str, float | None],
    minor: Mapping[str, float | None],
    pathology: Mapping[str, int],
    rtf: Mapping[str, float | None],
) -> list[str]:
    """The decision rule (spec "Decision rule"): the first model of the result is the recommendation."""

    def key(model: str) -> tuple[Any, ...]:
        speed = rtf.get(model)
        return (
            round_half_up(meaning[model]),
            round_half_up(minor[model]),
            pathology[model],
            0 if model == baseline else 1,
            speed is None,
            speed if speed is not None else 0.0,
            models.index(model),
        )

    return sorted(models, key=key)


def _per_1000(errors: float, words: float) -> float | None:
    return None if words <= 0 else errors / words * PER_MILLE


def bootstrap_intervals(
    run_id: str, words: Mapping[str, Sequence[int]], errors: Mapping[str, Sequence[int]], baseline: str
) -> tuple[dict[str, tuple[float, float] | None], dict[str, tuple[float, float] | None]]:
    """95 % intervals of each model's rate and of its difference from the baseline (model minus baseline).

    10,000 resamples of the recordings with replacement, drawn once for every model, from a generator seeded with the
    first 8 bytes of sha256(run id). A resample with no words has no rate and is left out of the percentiles.
    """
    seed = int.from_bytes(hashlib.sha256(run_id.encode("utf-8")).digest()[:8], "big")
    first = next(iter(words.values()))
    draws = np.random.default_rng(seed).integers(0, len(first), size=(BOOTSTRAP_RESAMPLES, len(first)))
    rates: dict[str, np.ndarray[Any, Any]] = {}
    for model, w in words.items():
        w_sum = np.asarray(w, dtype=np.int64)[draws].sum(axis=1)
        e_sum = np.asarray(errors[model], dtype=np.int64)[draws].sum(axis=1)
        out = np.full(BOOTSTRAP_RESAMPLES, np.nan)
        np.divide(e_sum * PER_MILLE, w_sum, out=out, where=w_sum > 0)
        rates[model] = out

    def interval(values: np.ndarray[Any, Any]) -> tuple[float, float] | None:
        finite = values[~np.isnan(values)]
        if finite.size == 0:
            return None
        low, high = np.percentile(finite, INTERVAL_PERCENTILES)
        return float(low), float(high)

    return (
        {m: interval(r) for m, r in rates.items()},
        {m: interval(r - rates[baseline]) for m, r in rates.items() if m != baseline},
    )


@dataclass(frozen=True)
class _Scores:
    meaning_errors: dict[str, int]
    minor_errors: dict[str, int]
    meaning_rate: dict[str, float | None]
    minor_rate: dict[str, float | None]
    per_recording_meaning: dict[str, list[int]]
    resolved: list[dict[str, Any]]  # the resolved verdicts
    unresolved: int
    ranking: list[str]
    meaning_ci: dict[str, tuple[float, float] | None]
    diff_ci: dict[str, tuple[float, float] | None]


def _score(core: _Core) -> _Scores:
    resolved = [v for v in core.verdicts if v["status"] == STATUS_RESOLVED]
    meaning = dict.fromkeys(core.models, 0)
    minor = dict.fromkeys(core.models, 0)
    by_recording = {m: dict.fromkeys(core.included, 0) for m in core.models}
    for v in resolved:
        for m in core.models:
            if m in v["correct_models"]:
                continue
            if v["severity"] == SEVERITY_MEANING:
                meaning[m] += 1
                by_recording[m][v["recording_id"]] += 1
            else:
                minor[m] += 1
    meaning_rate = {m: _per_1000(meaning[m], core.words[m]) for m in core.models}
    minor_rate = {m: _per_1000(minor[m], core.words[m]) for m in core.models}
    pathology = {m: core.overall["pathology"][m]["total"] for m in core.models}
    rtf = {m: core.runtime[m]["rtf"] for m in core.models if m in core.runtime}
    ranking = rank_models(core.models, core.baseline, meaning_rate, minor_rate, pathology, rtf)
    words = {m: [core.rec_words[r][m] for r in core.included] for m in core.models}
    per_rec = {m: [by_recording[m][r] for r in core.included] for m in core.models}
    meaning_ci, diff_ci = bootstrap_intervals(core.run_id, words, per_rec, core.baseline)
    return _Scores(
        meaning,
        minor,
        meaning_rate,
        minor_rate,
        per_rec,
        resolved,
        len(core.verdicts) - len(resolved),
        ranking,
        meaning_ci,
        diff_ci,
    )


# ----------------------------------------------------------------------------------------------------------------
# Markdown helpers


def _cell(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    lines = ["| " + " | ".join(_cell(h) for h in headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return [*lines, ""]


def _f(value: float | None, digits: int = 3) -> str:
    return NA if value is None else f"{value:.{digits}f}"


def _rate1(value: float | None, *, sign: bool = False) -> str:
    """A decision figure at one decimal, rounded half-up like `rank_models`, so what is shown never contradicts the
    order (8.25 shows as 8.3, where `format` would give 8.2)."""
    if value is None:
        return NA
    return f"{round_half_up(value):{'+' if sign else ''}f}"


def _share(part: int, whole: int) -> float | None:
    return None if whole == 0 else part / whole


def _ci(interval: tuple[float, float] | None) -> str:
    return NA if interval is None else f"{_rate1(interval[0])} to {_rate1(interval[1])}"


def _includes_zero(interval: tuple[float, float] | None) -> bool:
    return interval is not None and interval[0] <= 0 <= interval[1]


def _fence(text: str) -> str:
    """A backtick fence longer than any run of backticks in `text`, so the text cannot close it."""
    longest = current = 0
    for char in text:
        current = current + 1 if char == "`" else 0
        longest = max(longest, current)
    return "`" * max(3, longest + 1)


# ----------------------------------------------------------------------------------------------------------------
# Sections


def _header(core: _Core) -> list[str]:
    lines = [f"# Transcription model comparison {core.run_id}", ""]
    rows = [
        (m, core.families[m], "baseline (production)" if m == core.baseline else "candidate", core.words[m])
        for m in core.models
    ]
    lines += _table(("Model", "Family", "Role", "Words"), rows)
    lines += [f"Recordings included: {len(core.included)}. Recordings excluded: {len(core.excluded)}.", ""]
    if core.unchecked:
        lines += [
            f"{core.unchecked} recordings' verdicts carry no span fingerprint and could not be checked against "
            f"{SPANS_FILE}.",
            "",
        ]
    if core.excluded:
        rows = [(e["recording_id"], e["reason"], ", ".join(e["models"]) or "-") for e in core.excluded]
        lines += _table(("Excluded recording", "Reason", "Models"), rows)
    return lines


def _recommendation(core: _Core, s: _Scores) -> list[str]:
    best = s.ranking[0]
    base = core.baseline
    lines = [
        "## Recommendation",
        "",
        "Rule: recommend the model with the fewest adjudicated `meaning` errors per 1,000 words, with no "
        "minimum margin over the baseline. Values equal when rounded half-up to one decimal are ordered by fewer "
        "`minor` errors per "
        "1,000 words, then fewer pathology flags, then the baseline, then the lower real-time factor. The intervals "
        "are 95 % bootstrap intervals over the recordings (10,000 resamples, seed from the run id) and are information "
        "only; they do not change the recommendation.",
        "",
    ]
    if best == base:
        lines += [f"**Outcome: keep the production model** ({base}).", ""]
    else:
        lines += [f"**Outcome: recommend {best}** over the baseline {base}.", ""]
        diff = _diff(s, best, base)
        if diff is not None:
            lines += [
                f"Difference in meaning errors per 1,000 words, {best} minus the baseline: {_rate1(diff, sign=True)}.",
                "",
            ]
        if _includes_zero(s.diff_ci.get(best)):
            lines += ["The interval of the difference includes zero: the difference is within noise.", ""]
    rows = []
    for place, m in enumerate(s.ranking, start=1):
        diff = _diff(s, m, base)
        noise = ""
        if m != base:
            noise = "within noise" if _includes_zero(s.diff_ci.get(m)) else ""
        rtf = core.runtime.get(m, {}).get("rtf")
        rows.append(
            (
                place,
                m,
                _rate1(s.meaning_rate[m]),
                _ci(s.meaning_ci.get(m)),
                "-" if m == base else _rate1(diff, sign=True),
                "-" if m == base else _ci(s.diff_ci.get(m)),
                noise,
                _rate1(s.minor_rate[m]),
                core.overall["pathology"][m]["total"],
                _f(rtf),
            )
        )
    lines += _table(
        (
            "Rank",
            "Model",
            "Meaning / 1,000 words",
            "95 % interval",
            "Difference from baseline",
            "95 % interval of the difference",
            "Noise",
            "Minor / 1,000 words",
            "Pathology flags",
            "RTF",
        ),
        rows,
    )
    return lines


def _diff(s: _Scores, model: str, base: str) -> float | None:
    a, b = s.meaning_rate[model], s.meaning_rate[base]
    return None if a is None or b is None else a - b


def _adjudicated(core: _Core, s: _Scores) -> list[str]:
    rows = [
        (
            m,
            core.words[m],
            s.meaning_errors[m],
            _f(s.meaning_rate[m], 2),
            s.minor_errors[m],
            _f(s.minor_rate[m], 2),
        )
        for m in core.models
    ]
    return [
        "## Adjudicated errors per 1,000 words",
        "",
        "A model errs on a resolved graded span when it is not among the correct models; the severity is the "
        "verdict's. "
        f"Unresolved spans ({s.unresolved}) count toward no model.",
        "",
        *_table(("Model", "Words", "Meaning errors", "Meaning / 1,000", "Minor errors", "Minor / 1,000"), rows),
    ]


def _span_of(core: _Core) -> dict[str, dict[str, Any]]:
    return {sp["id"]: sp for sp in core.spans}


def _win_table(core: _Core, title: str, intro: str, picked: list[dict[str, Any]]) -> list[str]:
    rows = [(m, sum(1 for v in picked if m in v["correct_models"]), len(picked)) for m in core.models]
    return [
        f"## {title}",
        "",
        f"{intro} Spans counted: {len(picked)}.",
        "",
        *_table(("Model", "Correct", "Spans", "Share"), [(m, c, n, _f(_share(c, n))) for m, c, n in rows]),
    ]


def _counts(core: _Core, s: _Scores) -> list[str]:
    by_class = core.overall["spans"]["by_class"]
    auto = by_class[CLASS_FORMATTING] + by_class[CLASS_FILLER]
    answered = [v for v in s.resolved if v["source"] == SOURCE_USER]
    overridden = sum(1 for v in answered if set(v["correct_models"]) != set(v["agent_grade"]))
    agreed = len(answered) - overridden
    defaults = sum(1 for v in core.verdicts if v["source"] == SOURCE_AGENT_DEFAULT)
    return [
        "## Adjudication counts",
        "",
        *_table(
            ("Count", "Spans"),
            [
                ("Auto-resolved (formatting and filler)", auto),
                ("Graded (minor and material)", len(core.verdicts)),
                ("Resolved verdicts", len(s.resolved)),
                ("Agent defaults (blank answers)", defaults),
                ("User-overridden (answered; correct models differ from the agent's grade)", overridden),
                ("Unresolved", s.unresolved),
            ],
        ),
        f"Agent-user agreement rate (verdicts the user answered): {_f(_share(agreed, len(answered)))} "
        f"({agreed} of {len(answered)}).",
        "",
    ]


def _quantization(core: _Core, s: _Scores) -> list[str]:
    if INT8_KEY not in core.models or FP32_KEY not in core.models:
        return []
    quant = core.overall["quantization"]
    only_int8 = sum(1 for v in s.resolved if INT8_KEY in v["correct_models"] and FP32_KEY not in v["correct_models"])
    only_fp32 = sum(1 for v in s.resolved if FP32_KEY in v["correct_models"] and INT8_KEY not in v["correct_models"])

    def gap(rates: Mapping[str, float | None]) -> str:
        a, b = rates[FP32_KEY], rates[INT8_KEY]
        return NA if a is None or b is None else f"{a - b:+.2f}"

    return [
        "## Quantization",
        "",
        f"`{INT8_KEY}` against `{FP32_KEY}`.",
        "",
        *_table(
            ("Figure", "Value"),
            [
                ("WER, fp32 against int8 as reference", _f(quant["wer_fp32_vs_int8"])),
                ("WER, int8 against fp32 as reference", _f(quant["wer_int8_vs_fp32"])),
                ("Spans where their normalized texts differ (metrics)", quant["spans_differing"]),
                ("Meaning errors / 1,000, fp32 minus int8", gap(s.meaning_rate)),
                ("Minor errors / 1,000, fp32 minus int8", gap(s.minor_rate)),
                ("Resolved graded spans where only int8 is correct", only_int8),
                ("Resolved graded spans where only fp32 is correct", only_fp32),
            ],
        ),
    ]


def _metric_tables(core: _Core) -> list[str]:
    o = core.overall
    models = core.models
    lines = ["## Metrics", "", "### Words", ""]
    lines += _table(("Model", "Words"), [(m, core.words[m]) for m in models])
    lines += ["### Pairwise WER (reference in rows, hypothesis in columns)", ""]
    lines += _table(
        ("Reference", *models),
        [(r, *("-" if h == r else _f(o["pairwise_wer"][r][h]) for h in models)) for r in models],
    )
    u = o["unanimity"]
    lines += ["### Unanimity", ""]
    lines += _table(("Columns", "Unanimous", "Rate"), [(u["columns"], u["unanimous"], _f(u["rate"]))])
    lines += ["### Leave-one-out majority", ""]
    lines += _table(
        ("Model", "Majority columns", "Disagreements", "Per 100", "Contested columns"),
        [
            (
                m,
                o["loo_majority"][m]["majority_columns"],
                o["loo_majority"][m]["disagreements"],
                _f(o["loo_majority"][m]["per_100"]),
                o["loo_majority"][m]["contested_columns"],
            )
            for m in models
        ],
    )
    sp = o["spans"]
    lines += [f"### Spans (total {sp['total']})", ""]
    lines += _table(
        ("Class", "Spans", "Per 1,000 baseline words"),
        [(c, sp["by_class"][c], _f(sp["per_1000_baseline_words"][c])) for c in CLASSES],
    )
    lines += _table(("Tag", "Spans"), [(t, sp["by_tag"][t]) for t in TAGS])
    lines += ["### Pathology flags", ""]
    lines += _table(
        ("Model", *PATHOLOGY_KINDS, "Total"),
        [(m, *(o["pathology"][m][k] for k in PATHOLOGY_KINDS), o["pathology"][m]["total"]) for m in models],
    )
    lines += ["### Confidence", ""]
    lines += _table(
        ("Model", "Segments", "Mean avg logprob", "P10 avg logprob", "Non-finite avg logprob", "No-speech over 0.6"),
        [
            (
                m,
                c["segments"],
                _f(c["mean_avg_logprob"]),
                _f(c["p10_avg_logprob"]),
                c["non_finite_avg_logprob"],
                c["no_speech_over_0_6"],
            )
            for m in models
            if (c := o["confidence"].get(m)) is not None
        ],
    )
    lines += [
        "### Runtime",
        "",
        "Peak memory is the run process's high-water mark when the model's pairs were done, so a model that ran "
        "after a larger one in the same process shows at least that model's peak.",
        "",
    ]
    lines += _table(
        ("Model", "RTF", "Peak memory (MB)", "Truncated cuts"),
        [
            (
                m,
                *(
                    (_f(r["rtf"]), _f(r["peak_rss_mb"], 1), r["truncated_cuts"])
                    if (r := core.runtime.get(m))
                    else (NA,) * 3
                ),
            )
            for m in models
        ],
    )
    return lines


# ----------------------------------------------------------------------------------------------------------------
# Tag agreement and pipeline signals (a problem gives a note, never a refusal)


def _tag_figures(block: Any, where: str) -> dict[str, Any]:
    block = _obj(block, where)
    _count(block.get("recordings"), f"{where}.recordings")
    _opt_at(block, "agreement_rate", f"{where}.agreement_rate")
    if _nullable_at(block, "differs_from_baseline", f"{where}.differs_from_baseline") is not None:
        _count(block["differs_from_baseline"], f"{where}.differs_from_baseline")
    _opt_at(block, "mean_target_confidence", f"{where}.mean_target_confidence")
    return block


def _load_tags(run_dir: Path, run_id: str) -> tuple[dict[str, Any] | None, str]:
    """(the summary, a note). With no summary the note says why and which command to run; a schema 1 summary comes
    with a note that it could not be checked."""
    again = f"run `vi compare tag {run_id}`"
    try:
        doc = _obj(_read_json(run_dir / TAGS_SUMMARY_FILE), "the document")
    except _Invalid as exc:
        missing = not (run_dir / TAGS_SUMMARY_FILE).exists()
        return None, (f"{TAGS_SUMMARY_FILE} is missing; {again}" if missing else f"{TAGS_SUMMARY_FILE} {exc}; {again}")
    try:
        if doc.get("run_id") != run_id:
            raise _Invalid("is for another run")
        version = doc.get("schema_version")
        if type(version) is not int or version not in TAG_SCHEMAS:
            raise _Invalid("has a schema_version this report does not read")
        if version == 2:  # noqa: PLR2004 -- the schema that carries tags_sha256
            try:
                actual = hashlib.sha256((run_dir / TAGS_FILE).read_bytes()).hexdigest()
            except OSError:
                actual = None
            if actual is None or doc.get("tags_sha256") != actual:
                return None, f"{TAGS_SUMMARY_FILE} does not belong to {TAGS_FILE}; run `vi compare tag {run_id}` again"
        floor = _obj(doc.get("noise_floor"), "noise_floor")
        _count(floor.get("repeats"), "noise_floor.repeats")
        _opt_at(floor, "baseline_repeat_disagreement", "noise_floor.baseline_repeat_disagreement")
        _opt_at(floor, "baseline_vs_stored_disagreement", "noise_floor.baseline_vs_stored_disagreement")
        summary = _obj(doc.get("models_summary"), "models_summary")
        for model, entry in summary.items():
            entry = _obj(entry, f"models_summary.{model}")
            _tag_figures(entry.get("figures"), f"models_summary.{model}.figures")
            by_method = _obj(entry.get("by_method"), f"models_summary.{model}.by_method")
            for method in METHODS:
                _tag_figures(by_method.get(method), f"models_summary.{model}.by_method.{method}")
    except _Invalid as exc:
        return None, f"{TAGS_SUMMARY_FILE} was not used: {exc}; {again}"
    note = (
        f"{TAGS_SUMMARY_FILE} is schema 1: it could not be checked against {TAGS_FILE}."
        if doc["schema_version"] == 1
        else ""
    )
    return doc, note


def _tag_section(core: _Core, run_dir: Path) -> list[str]:
    lines = ["## Tag agreement", ""]
    doc, note = _load_tags(run_dir, core.run_id)
    if doc is None:
        return [*lines, f"Not shown: {note}.", ""]
    if note:
        lines += [f"Note: {note}", ""]
    floor = doc["noise_floor"]
    spread = floor["baseline_repeat_disagreement"]
    summary = doc["models_summary"]
    base_rate = summary.get(core.baseline, {}).get("figures", {}).get("agreement_rate")
    rows = []
    for m in core.models:
        entry = summary.get(m)
        if entry is None:
            continue
        fig, methods = entry["figures"], entry["by_method"]
        within = (
            m != core.baseline
            and spread is not None
            and base_rate is not None
            and fig["agreement_rate"] is not None
            # rates are shares of a few recordings: compare at NOISE_DECIMALS, so 0.95 - 0.85 equals a 0.1 floor
            and round(abs(fig["agreement_rate"] - base_rate), NOISE_DECIMALS) < round(spread, NOISE_DECIMALS)
        )
        rows.append(
            (
                m,
                fig["recordings"],
                _f(fig["agreement_rate"]),
                f"{_f(methods['single']['agreement_rate'])} (n={methods['single']['recordings']})",
                f"{_f(methods['bulk']['agreement_rate'])} (n={methods['bulk']['recordings']})",
                "-" if fig["differs_from_baseline"] is None else fig["differs_from_baseline"],
                _f(fig["mean_target_confidence"]),
                NOISE_NOTE if within else "",
            )
        )
    lines += _table(
        (
            "Model",
            "Recordings",
            "Agreement rate",
            "Single",
            "Bulk",
            "Differs from baseline",
            "Mean target confidence",
            "Noise",
        ),
        rows,
    )
    lines += [
        f"Noise floor ({floor['repeats']} repeats): baseline repeat disagreement "
        + (_f(spread) if spread is not None else "none (one repeat: no noise floor)")
        + f"; baseline disagreement with the stored suggestion {_f(floor['baseline_vs_stored_disagreement'])}.",
        "",
        "Caveat: the reviewer saw the baseline's suggestion, so these figures favour the baseline (anchoring); the "
        "single and bulk columns split them by review method.",
        "",
        "Tag agreement is information only and does not change the decision rule.",
        "",
    ]
    return lines


def _signals_groups(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    groups = _list(doc.get("groups"), "groups")
    for i, raw in enumerate(groups):
        g = _obj(raw, f"groups[{i}]")
        _str(g.get("model_name"), f"groups[{i}].model_name")
        if _nullable_at(g, "model_version", f"groups[{i}].model_version") is not None:
            _str(g["model_version"], f"groups[{i}].model_version")
        t = _obj(g.get("transcription"), f"groups[{i}].transcription")
        for name in ("transcripts", "failed", "rtf_rows"):
            _count(t.get(name), f"groups[{i}].transcription.{name}")
        for name in ("failure_rate", "rtf_median", "rtf_p90"):
            _opt_at(t, name, f"groups[{i}].transcription.{name}")
        tg = _obj(g.get("tagging"), f"groups[{i}].tagging")
        for name in ("suggestions", "repaired"):
            _count(tg.get(name), f"groups[{i}].tagging.{name}")
        for name in ("mean_confidence", "repaired_share"):
            _opt_at(tg, name, f"groups[{i}].tagging.{name}")
        buckets = _obj(tg.get("buckets"), f"groups[{i}].tagging.buckets")
        for b in BUCKETS:
            entry = _obj(buckets.get(b), f"groups[{i}].tagging.buckets.{b}")
            _count(entry.get("count"), f"groups[{i}].tagging.buckets.{b}.count")
            _opt_at(entry, "share", f"groups[{i}].tagging.buckets.{b}.share")
        r = _obj(g.get("review"), f"groups[{i}].review")
        for name in ("reviews", "discards"):
            _count(r.get(name), f"groups[{i}].review.{name}")
        for name in ("discard_rate", "override_rate", "transcript_issue_rate"):
            _opt_at(r, name, f"groups[{i}].review.{name}")
        for block, names in (("by_bucket", BUCKETS), ("by_method", METHODS)):
            inner = _obj(r.get(block), f"groups[{i}].review.{block}")
            for name in names:
                entry = _obj(inner.get(name), f"groups[{i}].review.{block}.{name}")
                _count(entry.get("reviews"), f"groups[{i}].review.{block}.{name}.reviews")
                _count(entry.get("overrides"), f"groups[{i}].review.{block}.{name}.overrides")
                _opt_at(entry, "override_rate", f"groups[{i}].review.{block}.{name}.override_rate")
    return groups


def _signals_section(run_dir: Path, run_id: str) -> list[str]:
    lines = ["## Pipeline signals per transcript model", ""]
    again = f"run `vi compare signals {run_id}`"
    path = run_dir / SIGNALS_FILE
    if not path.exists():
        return [*lines, f"Not shown: {SIGNALS_FILE} is missing; {again}.", ""]
    try:
        doc = _obj(_read_json(path), "the document")
        if doc.get("run_id") != run_id:
            raise _Invalid("is for another run")
        if type(doc.get("schema_version")) is not int or doc["schema_version"] != SIGNALS_SCHEMA:
            raise _Invalid("has a schema_version this report does not read")
        without_name = _count(doc.get("transcripts_without_model_name"), "transcripts_without_model_name")
        groups = _signals_groups(doc)
    except _Invalid as exc:
        return [*lines, f"Not shown: {SIGNALS_FILE} was not used: {exc}; {again}.", ""]
    rows, split = [], []
    for g in groups:
        t, tg, r = g["transcription"], g["tagging"], g["review"]
        who = (g["model_name"], g["model_version"] or NA)
        shares = " / ".join(_f(tg["buckets"][b]["share"]) for b in BUCKETS)
        rows.append(
            (
                *who,
                t["transcripts"],
                _f(t["failure_rate"]),
                _f(t["rtf_median"]),
                _f(t["rtf_p90"]),
                tg["suggestions"],
                shares,
                _f(tg["mean_confidence"]),
                _f(tg["repaired_share"]),
                r["reviews"],
                _f(r["discard_rate"]),
                _f(r["override_rate"]),
                _f(r["transcript_issue_rate"]),
            )
        )
        split.append(
            (
                *who,
                *(f"{_f(r['by_bucket'][b]['override_rate'])} (n={r['by_bucket'][b]['reviews']})" for b in BUCKETS),
                *(f"{_f(r['by_method'][m]['override_rate'])} (n={r['by_method'][m]['reviews']})" for m in METHODS),
            )
        )
    lines += _table(
        (
            "Model",
            "Version",
            "Transcripts",
            "Failure rate",
            "RTF median",
            "RTF p90",
            "Suggestions",
            "Buckets high / low / new",
            "Mean confidence",
            "Repaired share",
            "Reviews",
            "Discard rate",
            "Override rate",
            "Transcript-issue rate",
        ),
        rows,
    )
    lines += ["Override rate by bucket and by review method:", ""]
    lines += _table(("Model", "Version", *BUCKETS, *METHODS), split)
    if without_name:
        lines += [f"Transcripts without a model name (in no group): {without_name}.", ""]
    return lines


# ----------------------------------------------------------------------------------------------------------------
# Caveats and the appendix


def _vad_totals(manifest: Mapping[str, Any], included: Sequence[str]) -> tuple[int, int, int]:
    """(dropped chunks, unmatched segments, recordings with no count), over the included recordings. A recording whose
    `vad` is missing, malformed, has an error or has a null count is one with no count."""
    entries = manifest.get("recordings")
    by_id: dict[str, Any] = {}
    if isinstance(entries, list):
        by_id = {
            e["recording_id"]: e for e in entries if isinstance(e, dict) and isinstance(e.get("recording_id"), str)
        }
    dropped = unmatched = no_count = 0
    for rid in included:
        vad = by_id.get(rid, {}).get("vad")
        found = vad.get("dropped_chunks") if isinstance(vad, dict) else None
        unmatched_found = vad.get("unmatched_segments") if isinstance(vad, dict) else None
        if (
            not isinstance(vad, dict)
            or vad.get("error") is not None
            or type(found) is not int
            or type(unmatched_found) is not int
            or found < 0
            or unmatched_found < 0
        ):
            no_count += 1
            continue
        dropped += found
        unmatched += unmatched_found
    return dropped, unmatched, no_count


def _caveats(core: _Core, manifest: Mapping[str, Any]) -> list[str]:
    dropped, unmatched, no_count = _vad_totals(manifest, core.included)
    return [
        "## Caveats",
        "",
        "- Shared-error blind spot: a span exists only where the models differ, so an error that every model makes the "
        "same way is no span and cannot show here.",
        "- Each cut was decoded alone, without the audio around it; that may cost Whisper and the LLM decoders a "
        "little.",
        f"- Baseline VAD check, summed over the included recordings: {dropped} VAD chunks the baseline dropped as "
        f"empty, {unmatched} baseline segments with no VAD chunk; {no_count} recordings have no count (null, an "
        "error or no entry).",
        "- This comparison of six models stands in for the initial change's gate M2 by-eye check of `small.en`.",
        "",
    ]


def _deciding_spans(core: _Core, s: _Scores) -> tuple[str | None, list[dict[str, Any]]]:
    """(the compared model, the resolved meaning verdicts where it and the baseline differ in correctness); no model
    to compare when the baseline is the only one."""
    compared = (
        next((m for m in s.ranking if m != core.baseline), None) if s.ranking[0] == core.baseline else s.ranking[0]
    )
    if compared is None:  # the baseline is the run's only model
        return None, []
    picked = [
        v
        for v in s.resolved
        if v["severity"] == SEVERITY_MEANING
        and (compared in v["correct_models"]) != (core.baseline in v["correct_models"])
    ]
    return compared, picked


def _appendix(core: _Core, s: _Scores) -> list[str]:
    compared, picked = _deciding_spans(core, s)
    if compared is None:
        return []
    spans = _span_of(core)
    lines = [
        "## Appendix: spans that decided it",
        "",
        f"Resolved `meaning` spans where {compared} and the baseline {core.baseline} differ in correctness: "
        f"{len(picked)}. Texts are shown as written, in fenced blocks; `[correct]` marks a model among the "
        "correct ones.",
        "",
    ]
    for v in picked:
        span = spans[v["span_id"]]
        body = [
            f"{'[correct]' if m in v['correct_models'] else '         '} {m}: {span['texts'].get(m, '')}"
            for m in core.models
        ]
        if v["correct_text"] is not None:
            body.append(f"correct text: {v['correct_text']}")
        else:  # a span that separates the pair has a correct model
            body.append("correct: as " + ", ".join(v["correct_models"]))
        fence = _fence("\n".join(body))
        lines += [
            f"### {v['span_id']}",
            "",
            f"Recording {span['recording_id']}, segment {span['segment']}, {span['start']:.2f} to {span['end']:.2f} s.",
            "",
            fence,
            *[line.replace("\r", " ") for part in body for line in part.split("\n")],
            fence,
            "",
        ]
    return lines


# ----------------------------------------------------------------------------------------------------------------
# Command


@dataclass(frozen=True)
class ReportResult:
    path: Path
    recommended: str
    keep_baseline: bool
    meaning_rate: float | None
    baseline_rate: float | None


def build_report(core: _Core, s: _Scores, manifest: Mapping[str, Any], run_dir: Path, *, aggregate_only: bool) -> str:
    graded = s.resolved
    spans = _span_of(core)
    contested = [v for v in graded if spans[v["span_id"]]["contested_for"]]
    domain = [v for v in graded if TAG_DOMAIN_TERM in spans[v["span_id"]]["tags"]]
    lines = [
        *_header(core),
        *_recommendation(core, s),
        *_adjudicated(core, s),
        *_win_table(
            core,
            "Contested-span win rate",
            "A contested span is a resolved graded span with at least one contested column; a model wins when it is "
            "among the correct models.",
            contested,
        ),
        *_win_table(
            core,
            "Domain-term accuracy",
            "The share of resolved graded `domain_term` spans where the model is among the correct models.",
            domain,
        ),
        *_counts(core, s),
        *_quantization(core, s),
        *_metric_tables(core),
        *_tag_section(core, run_dir),
        *_signals_section(run_dir, core.run_id),
        *_caveats(core, manifest),
    ]
    if not aggregate_only:
        lines += _appendix(core, s)
    return "\n".join(lines).rstrip("\n") + "\n"


def execute_report(settings: Settings, run_id: str, *, aggregate_only: bool = False) -> ReportResult:
    """Write `report.md` (or `report-aggregate.md`); raises `CompareError` (exit 2), writing nothing, on a core
    input that is unusable or a graded span without a verdict."""
    run_dir, recording_ids, manifest = _load_run(settings, run_id)
    core = _load_core(run_dir, run_id, manifest, recording_ids)
    scores = _score(core)
    text = build_report(core, scores, manifest, run_dir, aggregate_only=aggregate_only)
    target = run_dir / (AGGREGATE_FILE if aggregate_only else REPORT_FILE)
    mf.write_text_atomic(target, text)
    best = scores.ranking[0]
    return ReportResult(
        target, best, best == core.baseline, scores.meaning_rate[best], scores.meaning_rate[core.baseline]
    )


def report_command(
    run: Annotated[str, typer.Argument(help="The run id (the folder under comparisons/).")],
    aggregate_only: Annotated[
        bool, typer.Option("--aggregate-only", help="Write report-aggregate.md, which holds no transcript text.")
    ] = False,
) -> None:
    """Write the comparison report with the recommendation (report.md, or the text-free report-aggregate.md)."""
    try:
        result = execute_report(get_settings(), run, aggregate_only=aggregate_only)
    except CompareError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from exc
    outcome = "keep the production model" if result.keep_baseline else f"recommend {result.recommended}"
    typer.echo(
        f"report {run}: {outcome} (meaning errors per 1,000 words {_rate1(result.meaning_rate)}, "
        f"baseline {_rate1(result.baseline_rate)}); wrote {result.path}"
    )
