# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare clips RUN` (task 5.3; design D10 "File formats", rows 6 and 63).

Parses every `review/<recording_id>.md` of the run (every file present, so a second pass after the user's answers
sees the same files), picks the spans with `Confidence: low` or answer `unsure`, cuts one 16 kHz mono 16-bit WAV per
span to `clips/<recording_id>_<seg>_<span>.wav` (`review.clip_name`; the span's range padded by `PAD_S` seconds each
side, clamped to the recording) and fills the `Clip` field or cell of those spans through `review.set_clips`, so
every other byte of a file survives.

`clips/index.json` (task 6.6, rows 70 and 71) records what each clip was cut from: `{"schema_version": 1, "clips":
{"<clip file name>": {"span_fingerprint", "first", "last", "audio_sha256"}}}`, with `first` and `last` the padded range
in seconds before it is clamped to the audio's end. A selected span's clip is reused only when the file exists and its
entry matches the span's current fingerprint (`review.span_fingerprint`), padded range and the sample's audio sha256;
otherwise it is cut again (counted in `written`). A clip without an entry, an entry with a missing or mistyped field and
an unusable index all count as no match. The index is rewritten atomically after each recording's clips; entries of
clips the command does not select are kept as they are, and those clips are never touched. Before anything is written,
each recording with clips to make is checked against the input fingerprints in `key.json` as `apply-review` checks it
(`review.input_problems`): a review file whose spans changed since it was written refuses the command (`key_invalid`),
since a new clip would sit under the old text and range. A recording without fingerprints, or a missing or unreadable
`key.json`, is not checked (row 71).

Only the fields `review.span_fingerprint` hashes are read from `spans.jsonl`, and its text fields only to hash them.
A parse error, an audio path outside `RAW_DATA_DIR` or a changed audio file refuses the command (exit 2) before any clip
or review edit is written; a decode error on a later recording can stop the command part-way (earlier recordings keep
their clips, index entries and links, and a rerun resumes, since matching clips are reused). A span that starts at or
past the end of the decoded audio gets no clip and no link and is counted as `out_of_range`; a clip left from an
earlier cut of that span is deleted with its entry, and the span's own link to it is cleared. Only clips that match
their entry are linked. Messages hold ids,
counts and codes only (ADR-0016).
"""

import json
import math
import os
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import numpy as np
import typer

from voiceintake.compare import manifest as mf
from voiceintake.compare import paths
from voiceintake.compare.aligned import CLASS_MATERIAL, CLASS_MINOR
from voiceintake.compare.errors import (
    AUDIO_CHANGED,
    DECODE_ERROR,
    KEY_INVALID,
    REVIEW_INVALID,
    SAMPLE_INVALID,
    SPANS_MISSING,
    CompareError,
)
from voiceintake.compare.evaluate import SPANS_FILE, _load_run
from voiceintake.compare.review import (
    ANSWER_UNSURE,
    CLIPS_DIRNAME,
    KEY_FILE,
    REVIEW_DIRNAME,
    ReviewFile,
    _stored_key,
    _write_text_atomic,
    clip_link,
    clip_name,
    input_problems,
    parse_review_file,
    set_clips,
    span_fingerprint,
)
from voiceintake.compare.run import _sha256
from voiceintake.compare.sample import SampleRecording, load_sample
from voiceintake.config import Settings, get_settings
from voiceintake.stt.audio import TARGET_RATE, decode_audio

PAD_S = 2.0
INDEX_FILE = "index.json"
INDEX_SCHEMA_VERSION = 1
_INDEX_FIELDS = ("span_fingerprint", "first", "last", "audio_sha256")
_MAX_SECONDS = 1e7  # about 116 days: no recording is longer, and `* TARGET_RATE` stays far from overflow
CONFIDENCE_LOW = "low"
_INT16_MAX = 32767


@dataclass
class ClipsResult:
    written: int = 0
    existing: int = 0
    links_added: int = 0
    out_of_range: int = 0
    low: int = 0
    unsure: int = 0


def _selected(parsed: ReviewFile) -> dict[str, str]:
    """Span id to the reason (`low` or `unsure`) for each span that needs a clip; `unsure` wins when both apply."""
    chosen: dict[str, str] = {}
    for item in parsed.items:
        if item.answer.kind == ANSWER_UNSURE:
            chosen[item.span_id] = ANSWER_UNSURE
        elif item.confidence == CONFIDENCE_LOW:
            chosen[item.span_id] = CONFIDENCE_LOW
    return chosen


@dataclass(frozen=True)
class _Span:
    start: float
    end: float
    fingerprint: str


def _read_spans(run_dir: Path, wanted: set[str]) -> dict[str, _Span]:
    """Range and fingerprint of each wanted span from `spans.jsonl`; its text fields are only hashed."""
    found: dict[str, _Span] = {}
    try:
        for line in mf.jsonl_lines((run_dir / SPANS_FILE).read_text(encoding="utf-8")):
            record = json.loads(line)
            if record["id"] in wanted:
                start, end = record["start"], record["end"]
                if not all(_is_number(v) for v in (start, end)):
                    raise ValueError("a span bound is not a finite number")
                found[record["id"]] = _Span(float(start), float(end), span_fingerprint(record))
    except OSError, ValueError, KeyError, TypeError:
        raise CompareError(SPANS_MISSING, f"{SPANS_FILE} is missing or unreadable") from None
    if len(found) != len(wanted):
        raise CompareError(SPANS_MISSING, f"{len(wanted) - len(found)} review span(s) are not in {SPANS_FILE}")
    return found


def _check_inputs(run_dir: Path, recording_ids: set[str]) -> None:
    """Refuse (`key_invalid`, every span named) when a review file's spans changed since `review-files` wrote it."""
    stored = _stored_key(run_dir)
    if stored.unknown_schema or not stored.inputs_usable:
        raise CompareError(KEY_INVALID, f"{KEY_FILE} is of an unknown schema or its input fingerprints are unusable")
    entries = {rid: stored.inputs[rid] for rid in recording_ids if stored.inputs and rid in stored.inputs}
    if not entries:
        return
    records: dict[str, list[dict[str, Any]]] = {rid: [] for rid in entries}
    try:
        for line in mf.jsonl_lines((run_dir / SPANS_FILE).read_text(encoding="utf-8")):
            record = json.loads(line)
            if record["class"] in (CLASS_MATERIAL, CLASS_MINOR) and record["recording_id"] in records:
                records[record["recording_id"]].append(record)
        problems = [
            f"recording {rid}: {p}" for rid, entry in entries.items() for p in input_problems(entry, records[rid])
        ]
    except OSError, ValueError, KeyError, TypeError:
        raise CompareError(SPANS_MISSING, f"{SPANS_FILE} is missing or unreadable") from None
    if problems:
        raise CompareError(
            KEY_INVALID,
            f"{len(problems)} spans changed since their review files were written; "
            "run `vi compare review-files --force` first\n" + "\n".join(problems),
        )


def _is_number(value: Any) -> bool:
    """A finite int or float (not a bool) of a plausible size; the bound is compared first, so a huge JSON integer
    cannot overflow `math.isfinite` (security review, row 71)."""
    return type(value) in (int, float) and abs(value) <= _MAX_SECONDS and math.isfinite(value)


def _load_index(clips_dir: Path) -> dict[str, Any]:
    """The `clips` mapping of `clips/index.json` as stored; empty when the file is missing or unusable, so every
    selected clip is cut again."""
    try:
        doc = json.loads((clips_dir / INDEX_FILE).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    if not isinstance(doc, dict) or type(doc.get("schema_version")) is not int:
        return {}
    clips = doc.get("clips")
    if doc["schema_version"] != INDEX_SCHEMA_VERSION or not isinstance(clips, dict):
        return {}
    return clips


def _expected_entry(span: _Span, audio_sha256: str) -> dict[str, Any]:
    return {
        "span_fingerprint": span.fingerprint,
        "first": max(0.0, span.start - PAD_S),
        "last": span.end + PAD_S,
        "audio_sha256": audio_sha256,
    }


def _entry_matches(entry: Any, expected: dict[str, Any]) -> bool:
    """A stored entry describes this cut: every field present, of its type (bounds finite numbers, not bools), equal."""
    if not isinstance(entry, dict) or not all(name in entry for name in _INDEX_FIELDS):
        return False
    if not (_is_number(entry["first"]) and _is_number(entry["last"])):
        return False
    if not (isinstance(entry["span_fingerprint"], str) and isinstance(entry["audio_sha256"], str)):
        return False
    return all(entry[name] == expected[name] for name in _INDEX_FIELDS)


def _write_wav(path: Path, samples: np.ndarray) -> None:
    pcm = (np.clip(samples, -1.0, 1.0) * _INT16_MAX).astype("<i2")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle, wave.open(handle, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(TARGET_RATE)
            out.writeframes(pcm.tobytes())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _audio_path(settings: Settings, rec: SampleRecording) -> Path:
    """The recording's audio file, which must resolve to a place inside `RAW_DATA_DIR`."""
    root = Path(settings.RAW_DATA_DIR).resolve()
    path = (root / rec.audio_file).resolve()
    if not path.is_relative_to(root):
        raise CompareError(SAMPLE_INVALID, f"the audio path of recording {rec.recording_id} is outside RAW_DATA_DIR")
    return path


def _audio_unchanged(settings: Settings, rec: SampleRecording) -> None:
    path = _audio_path(settings, rec)
    try:
        actual = _sha256(path)
    except OSError as exc:
        raise CompareError(DECODE_ERROR, f"cannot read the audio: {type(exc).__name__}") from None
    if actual != rec.audio_sha256:
        raise CompareError(AUDIO_CHANGED, "the audio no longer matches the sampled sha256")


def execute_clips(settings: Settings, run_id: str) -> ClipsResult:
    """Cut the missing clips and fill the `Clip` links; see the module docstring.

    Raises `CompareError` (exit 2) when the run checks fail, a review file cannot be parsed, a needed audio file
    changed or cannot be decoded.
    """
    run_dir, _ids, _manifest = _load_run(settings, run_id)
    review_dir = run_dir / REVIEW_DIRNAME
    files = sorted(review_dir.glob("*.md"))
    if not files:
        raise CompareError(
            REVIEW_INVALID, f"no review files in {REVIEW_DIRNAME}/; run `vi compare review-files {run_id}`"
        )
    sample = {r.recording_id: r for r in load_sample(run_dir / paths.SAMPLE_FILE).recordings}
    clips_dir = run_dir / CLIPS_DIRNAME

    plans: list[tuple[Path, str, dict[str, str]]] = []  # review file, recording id, selected spans
    result = ClipsResult()
    for path in files:
        parsed = parse_review_file(path)  # a parse error refuses before anything is written
        if parsed.recording_id not in sample:
            raise CompareError(REVIEW_INVALID, f"{path.name} is not a recording of this run's sample")
        chosen = _selected(parsed)
        if chosen:
            plans.append((path, parsed.recording_id, chosen))
        for reason in chosen.values():
            if reason == ANSWER_UNSURE:
                result.unsure += 1
            else:
                result.low += 1
    _check_inputs(run_dir, {rid for _p, rid, _c in plans})
    spans = _read_spans(run_dir, {sid for _p, _r, chosen in plans for sid in chosen})
    index = _load_index(clips_dir)
    expected = {
        sid: _expected_entry(spans[sid], sample[rid].audio_sha256) for _path, rid, chosen in plans for sid in chosen
    }
    needs = {
        rid: [
            sid
            for sid in chosen
            if not ((clips_dir / clip_name(sid)).is_file() and _entry_matches(index.get(clip_name(sid)), expected[sid]))
        ]
        for _path, rid, chosen in plans
    }
    for rid, missing in needs.items():
        if missing:
            _audio_unchanged(settings, sample[rid])  # the checks precede the first write; a later decode can fail

    for path, rid, chosen in plans:
        missing = needs[rid]
        fresh = set(chosen) - set(missing)  # clips that match their entry, reused
        gone: set[str] = set()  # out of range now: an old link to its clip is cleared
        result.existing += len(fresh)
        if missing:
            try:
                audio = decode_audio(_audio_path(settings, sample[rid]), TARGET_RATE)
            except Exception as exc:
                raise CompareError(DECODE_ERROR, f"cannot decode the audio: {type(exc).__name__}") from None
            clips_dir.mkdir(exist_ok=True)
            for sid in missing:
                name, span = clip_name(sid), spans[sid]
                first = int(round(max(0.0, span.start - PAD_S) * TARGET_RATE))
                last = min(int(round((span.end + PAD_S) * TARGET_RATE)), len(audio))
                if int(round(span.start * TARGET_RATE)) >= len(audio) or last <= first:  # nothing of the span itself
                    result.out_of_range += 1
                    (clips_dir / name).unlink(missing_ok=True)  # a clip of an earlier cut of this span is stale
                    index.pop(name, None)
                    gone.add(sid)
                    continue
                _write_wav(clips_dir / name, audio[first:last])
                index[name] = expected[sid]
                fresh.add(sid)
                result.written += 1
            mf.write_json_atomic(clips_dir / INDEX_FILE, {"schema_version": INDEX_SCHEMA_VERSION, "clips": index})
        parsed = parse_review_file(path)
        links = {
            item.span_id: clip_link(item.span_id)
            for item in parsed.items
            if item.span_id in fresh and item.clip != clip_link(item.span_id)
        }
        links |= {
            item.span_id: "" for item in parsed.items if item.span_id in gone and item.clip == clip_link(item.span_id)
        }
        if links:
            with path.open(encoding="utf-8", newline="") as handle:  # keep CRLF and mixed line endings as they are
                text = handle.read()
            new = set_clips(text, rid, links)
            if new != text:
                _write_text_atomic(path, new)
                result.links_added += sum(
                    1
                    for item in parse_review_file(path).items
                    if item.span_id in links and item.clip == links[item.span_id]
                )
    return result


def clips_command(run: Annotated[str, typer.Argument(help="The run id (the folder under comparisons/).")]) -> None:
    """Cut WAV clips for low-confidence and unsure spans and link them in the review files."""
    try:
        result = execute_clips(get_settings(), run)
    except CompareError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from exc
    typer.echo(
        f"clips {run}: {result.written} written, {result.existing} existing, {result.links_added} links added "
        f"({result.low} low, {result.unsure} unsure, {result.out_of_range} out_of_range)"
    )
