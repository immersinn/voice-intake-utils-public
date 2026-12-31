# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare review-files RUN` and the review-file parser (tasks 5.1, 5.2; design D10 "File formats", rows 61 to 63).

Rendering reads `spans.jsonl` and `metrics.json` and writes `review/<recording_id>.md` plus `key.json`. The files
hold transcript text by design (they are the user's review material); messages, the summary line and parse errors
name counts, ids, files and field names only, never text (ADR-0016).

Public parser API (used by `clips` and `apply-review`):

- `parse_review_file(path) -> ReviewFile`: `recording_id` (the file stem), `labels` and `items` in file order. Each
  `ReviewItem` has `span_id`, `kind` (`material` or `minor`), `agent_grade` and `default` (a tuple of labels, `()` for
  `none`, None when blank), `confidence`, `severity` (None for a minor row), `rationale` (None for a minor row or when
  blank), `clip` (the raw value or None) and `answer` (an `Answer`). Blank fields come back as None: whether a span is
  graded is for `apply-review` to check. A non-blank value that cannot be parsed raises `ReviewParseError` (a
  `CompareError`, code `review_invalid`, exit 2) naming the file and span id, without any text.
- `parse_answer(text, labels) -> Answer`: kind `blank`, `default` (the user reviewed the span and accepts its default),
  `labels`, `none` (with non-empty `text`) or `unsure`. Values are
  read case-insensitively, spaces around commas ignored; raises `ValueError` with a text-free
  message.
- `has_entries(path) -> bool`: any agent field, Clip, Default or Answer is filled (the skip rule).
- `set_clips(text, recording_id, links) -> str`: fills only the `**Clip:**` value of those sections and the `Clip`
  cell of those minor rows (`links` maps span id to the value, see `clip_link`, or `""` to clear it); every other byte
  stays as it was.
- `span_fingerprint(record) -> str`: the sha256 of the fields a span's review entry is rendered from (task 6.6);
  `key_inputs(doc)` and `input_problems(entry, records)` read and check the fingerprints `key.json` stores.

`key.json` schema 2 stores, per recording written, the fingerprint of each reviewed span (`inputs`). A graded file is
kept only while its spans are unchanged; a schema-1 key, or a recording without inputs, is kept as it is, unchecked
(row 71).
"""

import hashlib
import json
import os
import random
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

import typer

from voiceintake.compare import manifest as mf
from voiceintake.compare import paths
from voiceintake.compare.aligned import CLASS_MATERIAL, CLASS_MINOR
from voiceintake.compare.errors import KEY_INVALID, REVIEW_INVALID, SPANS_MISSING, CompareError
from voiceintake.compare.evaluate import METRICS_FILE, SPANS_FILE, _load_run
from voiceintake.compare.sample import load_sample
from voiceintake.config import Settings, get_settings

SCHEMA_VERSION = 2
LEGACY_SCHEMA_VERSION = 1  # key.json without input fingerprints (run 01a20aec; row 71)
FINGERPRINT_FIELDS = ("id", "segment", "n", "class", "tags", "start", "end", "texts", "context")
REVIEW_DIRNAME = "review"
KEY_FILE = "key.json"
CLIPS_DIRNAME = "clips"

CONFIDENCES = ("high", "medium", "low")
SEVERITIES = ("meaning", "minor")
FIELD_NAMES = ("Agent grade", "Confidence", "Severity", "Rationale", "Clip", "Default", "Answer")
ROW_TAIL = ("Agent grade", "Confidence", "Clip", "Default", "Answer")  # the minor table's columns after the labels
MINOR_HEADING = "## Minor spans"
NOTHING = "(nothing)"
SECONDS_PER_MINUTE_TENTHS = 600

ANSWER_BLANK = "blank"
ANSWER_DEFAULT = "default"
ANSWER_LABELS = "labels"
ANSWER_NONE = "none"
ANSWER_UNSURE = "unsure"

_HEADING = re.compile(
    r"^## (?P<name>[^\r\n]*) · seg (?P<seg>\d{1,9}) · span (?P<n>\d{1,9}) · "
    r"[^·\r\n]+ · (?P<cls>[a-z]+)(?:, [a-z_, ]+)?$"
)
_ROW_SPAN = re.compile(r"^seg (?P<seg>\d{1,9}) · span (?P<n>\d{1,9}) · ")
_DEFAULT = re.compile(r"^\((?P<inner>.*)\)$")
_ESCAPE = re.compile(r"([\\|*_`])")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_SECTION, _MINOR, _OTHER = "section", "minor", "other"


class ReviewParseError(CompareError):
    """A review file value or structure that cannot be parsed. Names the file and span id, never any text."""

    def __init__(self, path: Path, span_id: str | None, message: str) -> None:
        where = f"{path.name}" + (f" span {span_id}" if span_id else "")
        super().__init__(REVIEW_INVALID, f"{where}: {message}")
        self.path = path
        self.span_id = span_id


@dataclass(frozen=True)
class Answer:
    """The user's answer: `text` is set only for kind `none`, `labels` only for kind `labels`."""

    kind: str
    labels: tuple[str, ...] = ()
    text: str | None = None


@dataclass(frozen=True)
class ReviewItem:
    span_id: str
    kind: str  # `material` or `minor`
    agent_grade: tuple[str, ...] | None
    confidence: str | None
    severity: str | None
    rationale: str | None
    clip: str | None
    default: tuple[str, ...] | None
    answer: Answer


@dataclass(frozen=True)
class ReviewFile:
    recording_id: str
    labels: tuple[str, ...]
    items: list[ReviewItem] = field(default_factory=list)


# ----------------------------------------------------------------------------------------------------------------
# Values and answers


def parse_labels(text: str, labels: Sequence[str]) -> tuple[str, ...]:
    """One or more of `labels`, separated by commas, in any case; repeats collapse. Raises ValueError (text-free)."""
    out: list[str] = []
    for part in text.split(","):
        label = part.strip().lower()
        if not label:
            raise ValueError("an empty label")
        if label not in labels:
            raise ValueError("a label is not one of the file's")
        if label not in out:
            out.append(label)
    return tuple(out)


def _parse_grade(value: str, labels: Sequence[str]) -> tuple[str, ...] | None:
    text = value.strip()
    if not text:
        return None
    return () if text.lower() == "none" else parse_labels(text, labels)


def _parse_default(value: str, labels: Sequence[str]) -> tuple[str, ...] | None:
    text = value.strip()
    if not text:
        return None
    match = _DEFAULT.match(text)
    grade = _parse_grade(match.group("inner"), labels) if match else None
    if grade is None:
        raise ValueError("not a grade in parentheses")
    return grade


def _parse_choice(value: str, choices: Sequence[str]) -> str | None:
    text = value.strip().lower()
    if not text:
        return None
    if text not in choices:
        raise ValueError(f"not one of {', '.join(choices)}")
    return text


def parse_answer(text: str, labels: Sequence[str]) -> Answer:
    """Blank, `default`, labels, `none: <correct text>` or `unsure`.

    Raises ValueError with a message that quotes nothing.
    """
    value = text.strip()
    if not value:
        return Answer(ANSWER_BLANK)
    if value.lower() == "unsure":
        return Answer(ANSWER_UNSURE)
    if value.lower() == "default":
        return Answer(ANSWER_DEFAULT)
    head, sep, rest = value.partition(":")
    if head.strip().lower() == "none":
        if not sep or not rest.strip():
            raise ValueError("`none` needs the correct text after a colon")
        return Answer(ANSWER_NONE, text=rest.strip())
    return Answer(ANSWER_LABELS, labels=parse_labels(value, labels))


# ----------------------------------------------------------------------------------------------------------------
# Scanning (shared by the parser, `has_entries` and `set_clips`)


def _unescape_cell(value: str) -> str:
    return value.replace("\\|", "|")


def _cell_bounds(line: str) -> list[tuple[int, int]]:
    """(start, end) offsets of each cell between the unescaped pipes of one table line (without its line ending)."""
    pipes: list[int] = []
    i = 0
    while i < len(line):
        if line[i] == "\\":
            i += 1
        elif line[i] == "|":
            pipes.append(i)
        i += 1
    return [(a + 1, b) for a, b in zip(pipes, pipes[1:], strict=False)]


def _content(line: str) -> str:
    return line.rstrip("\r\n")


def _cells(line: str) -> list[str]:
    content = _content(line)
    return [_unescape_cell(content[a:b].strip()) for a, b in _cell_bounds(content)]


@dataclass(frozen=True)
class _Block:
    kind: str
    start: int  # index of the heading line
    end: int  # index after the last line
    seg: int = 0
    n: int = 0


def _blocks(lines: Sequence[str]) -> list[_Block]:
    heads: list[tuple[int, str, int, int]] = []
    for i, line in enumerate(lines):
        if not line.startswith("## "):
            continue
        content = _content(line)
        match = _HEADING.match(content)
        if content == MINOR_HEADING:
            heads.append((i, _MINOR, 0, 0))
        elif match and match.group("cls") == CLASS_MATERIAL:
            heads.append((i, _SECTION, int(match.group("seg")), int(match.group("n"))))
        else:
            heads.append((i, _OTHER, 0, 0))
    ends = [h[0] for h in heads[1:]]
    ends.append(len(lines))
    return [_Block(kind, start, end, seg, n) for (start, kind, seg, n), end in zip(heads, ends, strict=False)]


def _field_lines(lines: Sequence[str], block: _Block) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for i in range(block.start + 1, block.end):
        for name in FIELD_NAMES:
            if lines[i].startswith(f"**{name}:**"):
                found.setdefault(name, []).append(i)
    return found


def _field_value(line: str, name: str) -> str:
    return _content(line)[len(f"**{name}:**") :].strip()


def _table_lines(lines: Sequence[str], block: _Block) -> list[int]:
    """Indexes of the table lines of a block after its header and separator rows."""
    return [i for i in range(block.start + 1, block.end) if lines[i].startswith("|")][2:]


def _read(path: Path) -> list[str]:
    try:
        return mf.text_lines(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        raise ReviewParseError(path, None, "the file cannot be read") from None


def has_entries(path: Path) -> bool:
    """True when any agent field, Clip, Default or Answer of the file is filled, anywhere in the file, or when the file
    cannot be read or parsed (an edit that breaks the structure must not let `review-files` overwrite it; row 69)."""
    try:
        lines = mf.text_lines(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return True
    for line in lines:
        if any(line.startswith(f"**{name}:**") and _field_value(line, name) for name in FIELD_NAMES):
            return True
    try:
        parse_review_file(path)
    except ReviewParseError:
        return True
    for line in lines:  # every minor row, even under a deleted heading or separator (Copilot round 2, row 69)
        cells = _cells(line) if line.startswith("|") else []
        if cells and _ROW_SPAN.match(cells[0]) and any(cells[-len(ROW_TAIL) :]):
            return True
    return False


# ----------------------------------------------------------------------------------------------------------------
# Parser


def _item(
    path: Path, span_id: str, kind: str, values: Mapping[str, str], labels: Sequence[str], *, minor: bool
) -> ReviewItem:
    def parse(name: str, parser: Any) -> Any:
        try:
            return parser(values.get(name, ""))
        except ValueError as exc:
            raise ReviewParseError(path, span_id, f"{name}: {exc}") from None

    return ReviewItem(
        span_id=span_id,
        kind=kind,
        agent_grade=parse("Agent grade", lambda v: _parse_grade(v, labels)),
        confidence=parse("Confidence", lambda v: _parse_choice(v, CONFIDENCES)),
        severity=None if minor else parse("Severity", lambda v: _parse_choice(v, SEVERITIES)),
        rationale=None if minor else (values.get("Rationale", "") or None),
        clip=values.get("Clip", "") or None,
        default=parse("Default", lambda v: _parse_default(v, labels)),
        answer=parse("Answer", lambda v: parse_answer(v, labels)),
    )


def _section_labels(path: Path, span_id: str, lines: Sequence[str], block: _Block) -> tuple[str, ...]:
    rows = [_cells(lines[i]) for i in _table_lines(lines, block)]
    labels = tuple(row[0].lower() for row in rows if row)
    if not labels:
        raise ReviewParseError(path, span_id, "the label table is missing")
    return labels


def _parse_section(path: Path, rid: str, lines: Sequence[str], block: _Block) -> tuple[tuple[str, ...], ReviewItem]:
    span_id = f"{rid}:{block.seg}:{block.n}"
    labels = _section_labels(path, span_id, lines, block)
    found = _field_lines(lines, block)
    values: dict[str, str] = {}
    for name in FIELD_NAMES:
        count = len(found.get(name, []))
        if count != 1:
            raise ReviewParseError(path, span_id, f"field **{name}:** is {'missing' if count == 0 else 'repeated'}")
        values[name] = _field_value(lines[found[name][0]], name)
    field_starts = {i for indexes in found.values() for i in indexes}
    for i in range(min(field_starts), block.end):
        if lines[i].strip() and i not in field_starts:
            raise ReviewParseError(path, span_id, "text outside a field line; write the value after the colon")
    return labels, _item(path, span_id, CLASS_MATERIAL, values, labels, minor=False)


def _parse_minor(
    path: Path, rid: str, lines: Sequence[str], block: _Block, errors: list[ReviewParseError] | None = None
) -> tuple[tuple[str, ...], list[ReviewItem]]:
    table = [i for i in range(block.start + 1, block.end) if lines[i].startswith("|")]
    for i in range(block.start + 1, block.end):
        if lines[i].strip() and not lines[i].startswith("|"):
            raise ReviewParseError(path, None, "text outside the minor table; the table rows are the only content")
    header = _cells(lines[table[0]]) if table else []
    tail = [c.lower() for c in header[-len(ROW_TAIL) :]]
    if len(header) <= len(ROW_TAIL) or header[0].lower() != "span" or tail != [n.lower() for n in ROW_TAIL]:
        raise ReviewParseError(path, None, "the minor table header is malformed")
    labels = tuple(c.lower() for c in header[1 : -len(ROW_TAIL)])
    items: list[ReviewItem] = []
    for i in table[2:]:
        cells = _cells(lines[i])
        match = _ROW_SPAN.match(cells[0]) if cells else None
        span_id = f"{rid}:{match.group('seg')}:{match.group('n')}" if match else None
        try:
            if match is None or len(cells) != len(header):
                raise ReviewParseError(path, span_id, "a minor table row is malformed")
            values: dict[str, str] = dict(zip(ROW_TAIL, cells[-len(ROW_TAIL) :], strict=True))
            items.append(_item(path, span_id or "", CLASS_MINOR, values, labels, minor=True))
        except ReviewParseError as exc:
            if errors is None:
                raise
            errors.append(exc)
    return labels, items


def parse_review_file(path: Path, errors: list[ReviewParseError] | None = None) -> ReviewFile:
    """Parse one review file strictly. Raises `ReviewParseError` (exit 2) naming the file and span id.

    With `errors`, a problem confined to one section, minor row or block is appended there and parsing goes on, so a
    caller can name every failing span at once (`apply-review`); an unreadable file still raises.
    """
    rid = path.stem
    lines = _read(path)
    labels: tuple[str, ...] | None = None
    items: list[ReviewItem] = []
    seen: set[str] = set()
    for block in _blocks(lines):
        try:
            if block.kind == _OTHER:
                raise ReviewParseError(path, None, "a heading is not a span section or the minor table")
            if block.kind == _SECTION:
                block_labels, parsed = _parse_section(path, rid, lines, block)
                new = [parsed]
            else:
                block_labels, new = _parse_minor(path, rid, lines, block, errors)
            if labels is not None and block_labels != labels:
                raise ReviewParseError(
                    path, new[0].span_id if new else None, "the labels differ from the file's others"
                )
        except ReviewParseError as exc:
            if errors is None:
                raise
            errors.append(exc)
            continue
        labels = block_labels
        for item in new:
            if item.span_id in seen:
                exc = ReviewParseError(path, item.span_id, "the span appears more than once")
                if errors is None:
                    raise exc
                errors.append(exc)
                continue
            seen.add(item.span_id)
            items.append(item)
    if len(set(labels or ())) != len(labels or ()):
        exc = ReviewParseError(path, None, "a label appears more than once")
        if errors is None:
            raise exc
        errors.append(exc)
    return ReviewFile(rid, labels or (), items)


# ----------------------------------------------------------------------------------------------------------------
# Clips


# Characters that break a file name somewhere: reserved on Windows or macOS, read as a line number by editors (`:`), or
# split by shells and terminals (whitespace). Control characters are replaced too (process retro round 6 F1).
RESERVED_NAME_CHARS = frozenset(':*?"<>|\\/') | frozenset(" \t")


def safe_file_stem(text: str) -> str:
    """`text` with every reserved, whitespace or control character replaced by `_`, for a generated file name."""
    return "".join("_" if ch in RESERVED_NAME_CHARS or not ch.isprintable() else ch for ch in text)


def clip_name(span_id: str) -> str:
    """A span's clip file name, `<recording_id>_<seg>_<span>.wav`: no `:`, which editors read as a line (row 67)."""
    return f"{safe_file_stem(span_id)}.wav"


def clip_link(span_id: str) -> str:
    """The `Clip` value for a span: a link to its WAV, relative to the review folder."""
    return f"[clip](../{CLIPS_DIRNAME}/{clip_name(span_id)})"


def _with_cell(line: str, start: int, end: int, value: str) -> str:
    content = _content(line)
    return content[:start] + f" {value} " + content[end:] + line[len(content) :]


def set_clips(text: str, recording_id: str, links: Mapping[str, str]) -> str:
    """`text` with the Clip value of each span in `links` set (`""` clears it); every other byte stays as it was."""
    lines = mf.text_lines(text)
    for block in _blocks(lines):
        if block.kind == _SECTION:
            span_id = f"{recording_id}:{block.seg}:{block.n}"
            indexes = _field_lines(lines, block).get("Clip")
            if span_id in links and indexes:
                value = f"**Clip:** {links[span_id]}" if links[span_id] else "**Clip:**"  # "" clears the value
                lines[indexes[0]] = value + lines[indexes[0]][len(_content(lines[indexes[0]])) :]
        elif block.kind == _MINOR:
            for i in _table_lines(lines, block):
                content = _content(lines[i])
                bounds = _cell_bounds(content)
                match = _ROW_SPAN.match(content[bounds[0][0] : bounds[0][1]].strip()) if bounds else None
                span_id = f"{recording_id}:{match.group('seg')}:{match.group('n')}" if match else ""
                if span_id in links and len(bounds) > len(ROW_TAIL):
                    start, end = bounds[-3]
                    lines[i] = _with_cell(lines[i], start, end, links[span_id])
    return "".join(lines)


# ----------------------------------------------------------------------------------------------------------------
# Rendering


def _escape(text: str) -> str:
    return _ESCAPE.sub(r"\\\1", " ".join(text.split()))


def _time(seconds: float) -> str:
    minutes, tenths = divmod(round(seconds * 10), SECONDS_PER_MINUTE_TENTHS)
    return f"{minutes:02d}:{tenths / 10:04.1f}"


def _range(span: Mapping[str, Any]) -> str:
    return f"{_time(span['start'])}–{_time(span['end'])}"


def _where(span: Mapping[str, Any]) -> str:
    return f"seg {span['segment']} · span {span['n']}"


def blind_labels(run_id: str, recording_id: str, model_keys: Sequence[str]) -> dict[str, str]:
    """Label (`a`, `b`, ...) to model key: the sorted keys shuffled with a seed from the run and recording (D10)."""
    seed = int.from_bytes(hashlib.sha256(f"{run_id}:{recording_id}".encode()).digest()[:8], "big")
    keys = sorted(model_keys)
    random.Random(seed).shuffle(keys)  # noqa: S311 -- blinding order, not security
    return {chr(ord("a") + i): key for i, key in enumerate(keys)}


def _span_text(span: Mapping[str, Any], key: str) -> str:
    return _escape(span["texts"].get(key, "")) or NOTHING


def _section(span: Mapping[str, Any], name: str, labels: Mapping[str, str]) -> list[str]:
    tags = "".join(f", {tag}" for tag in span["tags"])
    out = [
        f"## {_escape(name)} · {_where(span)} · {_range(span)} · {span['class']}{tags}",
        "",
        "| label | text |",
        "| --- | --- |",
    ]
    out += [f"| {label} | {_span_text(span, key)} |" for label, key in labels.items()]
    out.append("")
    for label, key in labels.items():
        ctx = span["context"].get(key) or {}
        parts = [_escape(ctx.get("before", "")), f"**{_span_text(span, key)}**", _escape(ctx.get("after", ""))]
        out.append(f"- ({label}) …{' '.join(p for p in parts if p)}…")
    out += ["", *(f"**{n}:**" for n in FIELD_NAMES[:5]), "", "**Default:**", "", "**Answer:**", ""]
    return out


def _minor_table(spans: Sequence[Mapping[str, Any]], labels: Mapping[str, str]) -> list[str]:
    head = ["span", *labels, *ROW_TAIL]
    out = [MINOR_HEADING, "", "| " + " | ".join(head) + " |", "| " + " | ".join("---" for _ in head) + " |"]
    for span in spans:
        cells = [
            f"{_where(span)} · {_range(span)}",
            *(_span_text(span, key) for key in labels.values()),
            "",
            "",
            "",
            "",
            "",
        ]
        out.append("| " + " | ".join(cells) + " |")
    return [*out, ""]


def render_review_file(
    run_id: str, recording_id: str, original_name: str, labels: Mapping[str, str], spans: Sequence[Mapping[str, Any]]
) -> str:
    """The review file for one recording. `labels` maps label to model key; `spans` are spans.jsonl records."""
    ordered = sorted(spans, key=lambda s: (s["start"], s["id"]))
    material = [s for s in ordered if s["class"] == CLASS_MATERIAL]
    minor = [s for s in ordered if s["class"] == CLASS_MINOR]
    out = [
        f"# {_escape(original_name)}",
        "",
        f"Recording {recording_id} · run {run_id} · {len(material)} material spans · {len(minor)} minor spans",
        "",
        "Answers: blank accepts the default; `default` accepts it as reviewed; or labels such as `b, d`; "
        "or `none: <correct text>`; or `unsure`.",
        "",
    ]
    if not material and not minor:
        out += ["No reviewable spans in this recording.", ""]
    for span in material:
        out += _section(span, original_name, labels)
    if minor:
        out += _minor_table(minor, labels)
    return "\n".join(out).rstrip("\n") + "\n"


# ----------------------------------------------------------------------------------------------------------------
# Input fingerprints (task 6.6, rows 70 and 71)


def span_fingerprint(record: Mapping[str, Any]) -> str:
    """sha256 hex of the canonical JSON of the span fields its review entry is rendered from (`FINGERPRINT_FIELDS`).

    The hash holds no text; the inputs are never logged. A missing field hashes as null.
    """
    fields = {name: record.get(name) for name in FINGERPRINT_FIELDS}
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8", "surrogatepass")).hexdigest()  # a lone surrogate must not crash


def key_inputs(doc: Mapping[str, Any]) -> dict[str, Any] | None:
    """The `inputs` of a `key.json` document: None for schema 1 (no fingerprints), else recording id to its raw entry.

    Raises ValueError (text-free) for an unknown `schema_version` (a bool is not a version) or schema-2 `inputs` that
    are missing or not an object. The entries are checked by `input_problems`.
    """
    version = doc.get("schema_version")
    if type(version) is not int or version not in (LEGACY_SCHEMA_VERSION, SCHEMA_VERSION):
        raise ValueError("its schema_version is not one this version reads")
    if version == LEGACY_SCHEMA_VERSION:
        return None
    inputs = doc.get("inputs")
    if not isinstance(inputs, dict):
        raise ValueError("its inputs are missing or not an object")
    return inputs


def inputs_malformed(entry: Any) -> bool:
    """A recording's stored fingerprints are unusable: not an object, or a value that is not 64 lowercase hex."""
    if not isinstance(entry, dict):
        return True
    return not all(isinstance(value, str) and _FINGERPRINT.fullmatch(value) for value in entry.values())


def input_problems(entry: Any, records: Sequence[Mapping[str, Any]]) -> list[str]:
    """Text-free problems of one recording's stored fingerprints against its current reviewable spans: the span ids
    must be the same and every fingerprint must match (a span added, removed or changed by a `metrics` re-run)."""
    if not isinstance(entry, dict):
        return ["its input fingerprints are not an object"]
    current = {record["id"]: span_fingerprint(record) for record in records}
    problems: list[str] = []
    for span_id, fingerprint in current.items():
        stored = entry.get(span_id)
        if span_id not in entry:
            problems.append(f"span {span_id}: no stored fingerprint (added since its review file was written)")
        elif not isinstance(stored, str) or not _FINGERPRINT.fullmatch(stored):
            problems.append(f"span {span_id}: its stored fingerprint is malformed")
        elif stored != fingerprint:
            problems.append(f"span {span_id}: changed since its review file was written")
    problems += [
        f"span {span_id}: fingerprinted but no longer a reviewable span of the run"
        for span_id in entry
        if span_id not in current
    ]
    return problems


# ----------------------------------------------------------------------------------------------------------------
# The command


@dataclass
class ReviewFilesResult:
    written: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    spans_by_class: dict[str, int] = field(default_factory=lambda: {CLASS_MATERIAL: 0, CLASS_MINOR: 0})


def _write_text_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:  # write line endings as given
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _load_inputs(
    run_dir: Path, run_id: str, recording_ids: Sequence[str]
) -> tuple[list[str], list[str], dict[str, list[dict[str, Any]]]]:
    """(included recording ids, model keys, spans by recording) from `metrics.json` and `spans.jsonl`.

    `metrics.json` must name this run, and its included ids must be distinct recordings of the sample (`recording_ids`),
    since they become file names; its model keys must be distinct strings (Copilot round 1, row 69).
    """
    hint = f"run `vi compare metrics {run_id}` first"
    try:
        doc = json.loads((run_dir / METRICS_FILE).read_text(encoding="utf-8"))
        included, models = list(doc["recordings_included"]), list(doc["models"])
        same_run = doc["run_id"] == run_id
        by_recording: dict[str, list[dict[str, Any]]] = {rid: [] for rid in included}
        for line in mf.jsonl_lines((run_dir / SPANS_FILE).read_text(encoding="utf-8")):
            record = json.loads(line)
            if record["class"] in (CLASS_MATERIAL, CLASS_MINOR) and record["recording_id"] in by_recording:
                by_recording[record["recording_id"]].append(record)
    except OSError, ValueError, KeyError, TypeError:
        raise CompareError(SPANS_MISSING, f"{SPANS_FILE} or {METRICS_FILE} is missing or unreadable; {hint}") from None
    if not same_run:
        raise CompareError(SPANS_MISSING, f"{METRICS_FILE} is for another run; {hint}")
    known = set(recording_ids)
    if len(set(included)) != len(included) or not all(isinstance(r, str) and r in known for r in included):
        raise CompareError(SPANS_MISSING, f"{METRICS_FILE} lists a recording that is not in the sample; {hint}")
    if not models or not all(isinstance(m, str) and m for m in models) or len(set(models)) != len(models):
        raise CompareError(SPANS_MISSING, f"{METRICS_FILE} has an unusable model list; {hint}")
    return included, models, by_recording


@dataclass(frozen=True)
class _StoredKey:
    recordings: dict[str, dict[str, str]]  # empty when the key is missing or unusable
    inputs: dict[str, Any] | None = None  # None: schema 1, no fingerprints
    inputs_usable: bool = True
    unknown_schema: bool = False


def _stored_key(run_dir: Path) -> _StoredKey:
    """An existing `key.json`: its recordings (empty when missing, unusable or of an unknown schema) and inputs."""
    try:
        doc = json.loads((run_dir / KEY_FILE).read_text(encoding="utf-8"))
        recordings = doc["recordings"]
        version = doc.get("schema_version")
    except OSError, ValueError, KeyError, TypeError, AttributeError:
        return _StoredKey({})
    if type(version) is not int or version not in (LEGACY_SCHEMA_VERSION, SCHEMA_VERSION):
        return _StoredKey({}, unknown_schema=True)
    if not isinstance(recordings, dict):
        return _StoredKey({})
    kept = {rid: m for rid, m in recordings.items() if isinstance(m, dict)}
    try:
        return _StoredKey(kept, key_inputs(doc))
    except ValueError:
        return _StoredKey(kept, None, inputs_usable=False)


def execute_review_files(settings: Settings, run_id: str, *, force: bool = False) -> ReviewFilesResult:
    """Write `review/<recording_id>.md` for each included recording and `key.json`; see the module docstring.

    Raises `CompareError` (exit 2), writing nothing, when the run checks fail or `spans.jsonl` or
    `metrics.json` is unusable.
    """
    run_dir, recording_ids, _manifest = _load_run(settings, run_id)
    included, models, by_recording = _load_inputs(run_dir, run_id, recording_ids)
    sample = load_sample(run_dir / paths.SAMPLE_FILE)
    names = {r.recording_id: r.original_name for r in sample.recordings}
    key: dict[str, dict[str, str]] = {}
    inputs: dict[str, dict[str, str]] = {}
    texts: dict[str, str] = {}
    result = ReviewFilesResult()
    try:
        for rid in included:
            key[rid] = blind_labels(run_id, rid, models)
            texts[rid] = render_review_file(run_id, rid, names.get(rid, rid), key[rid], by_recording[rid])
            inputs[rid] = {span["id"]: span_fingerprint(span) for span in by_recording[rid]}
            for span in by_recording[rid]:
                result.spans_by_class[span["class"]] += 1
    except KeyError, TypeError, AttributeError, ValueError:
        raise CompareError(
            SPANS_MISSING, f"{SPANS_FILE} has a record that cannot be used; run `vi compare metrics {run_id}`"
        ) from None
    review_dir = run_dir / REVIEW_DIRNAME
    skipped = [
        rid
        for rid in texts
        if not force and (review_dir / f"{rid}.md").exists() and has_entries(review_dir / f"{rid}.md")
    ]
    stored = _stored_key(run_dir)
    for rid in skipped:
        if stored.unknown_schema:
            raise CompareError(
                KEY_INVALID,
                f"recording {rid}: its review file holds grades or answers but {KEY_FILE} has a schema_version this "
                f"version does not read; restore {KEY_FILE} or regenerate with --force",
            )
        if rid not in stored.recordings:
            raise CompareError(
                KEY_INVALID,
                f"recording {rid}: its review file holds grades or answers but {KEY_FILE} has no usable entry for it; "
                f"restore {KEY_FILE} or regenerate with --force",
            )
        if stored.recordings[rid] != key[rid]:
            raise CompareError(
                KEY_INVALID,
                f"recording {rid}: the run's models changed since its review file was graded; "
                "regenerate with --force or restore the models",
            )
        if not stored.inputs_usable or (
            stored.inputs is not None and rid in stored.inputs and inputs_malformed(stored.inputs[rid])
        ):
            raise CompareError(
                KEY_INVALID,
                f"recording {rid}: its review file holds grades or answers but the input fingerprints in {KEY_FILE} "
                f"are unusable; restore {KEY_FILE} or regenerate with --force",
            )
        if stored.inputs is None or rid not in stored.inputs:
            del inputs[rid]  # a legacy entry is kept as it is, unchecked, and not adopted (row 71)
        elif input_problems(stored.inputs[rid], by_recording[rid]):
            raise CompareError(
                KEY_INVALID,
                f"recording {rid}: its spans changed since its review file was graded; regenerate with --force",
            )
        key[rid] = stored.recordings[rid]  # a graded file keeps its stored labels
    review_dir.mkdir(exist_ok=True)
    for rid, text in texts.items():
        if rid in skipped:
            result.skipped.append(rid)
            continue
        _write_text_atomic(review_dir / f"{rid}.md", text)
        result.written.append(rid)
    mf.write_json_atomic(
        run_dir / KEY_FILE,
        {"schema_version": SCHEMA_VERSION, "run_id": run_id, "recordings": key, "inputs": inputs},
    )
    return result


def review_files_command(
    run: Annotated[str, typer.Argument(help="The run id (the folder under comparisons/).")],
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite review files that already hold grades or answers.")
    ] = False,
) -> None:
    """Write the blind review files (review/<recording_id>.md) and key.json for the run."""
    try:
        result = execute_review_files(get_settings(), run, force=force)
    except CompareError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from exc
    classes = ", ".join(f"{name} {count}" for name, count in result.spans_by_class.items())
    typer.echo(f"review-files {run}: {len(result.written)} written, {len(result.skipped)} skipped, spans ({classes})")
    for rid in result.skipped:
        typer.echo(f"skipped {rid}: already has grades or answers (use --force to overwrite)")
