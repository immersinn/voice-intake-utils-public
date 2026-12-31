# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare apply-review RUN` (task 5.4; design D10 "File formats", rows 61 to 63; spec "User adjudication").

Parses every review file, checks them against `spans.jsonl` and `key.json`, and writes `verdicts.jsonl` (one line per
reviewed span, atomically). All problems are collected first, every failing span of a file included: any problem exits 2
with every failing file and span id named, and nothing is written (an existing `verdicts.jsonl` stays as it was).
`verdicts.jsonl` may hold the user's `none:` text (it stays in `comparisons/`); messages, the summary and errors give
counts, ids and file names only, never text (ADR-0016). A span answered `unsure` is `unresolved`; the command lists
those ids and still exits 0.

For each recording with input fingerprints in `key.json` (schema 2, task 6.6), the spans must be the ones its review
file was rendered from: the same span ids and the same fingerprints (`review.input_problems`), else `key_invalid` naming
each span. A recording without fingerprints (a schema-1 key, run 01a20aec) is applied unchecked and counted in the
summary line (row 71). A verdict of a recording whose inputs were checked carries `span_sha256`,
`review.span_fingerprint` of its span, which `report` checks against `spans.jsonl` (row 91); an unchecked
recording's verdicts carry none, so `report` counts them as unchecked instead of vouching for spans nobody compared
with the review.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any

import typer

from voiceintake.compare.aligned import CLASS_MATERIAL
from voiceintake.compare.errors import KEY_INVALID, REVIEW_INVALID, CompareError
from voiceintake.compare.evaluate import _load_run
from voiceintake.compare.review import (
    ANSWER_BLANK,
    ANSWER_DEFAULT,
    ANSWER_LABELS,
    ANSWER_NONE,
    ANSWER_UNSURE,
    KEY_FILE,
    REVIEW_DIRNAME,
    Answer,
    ReviewFile,
    ReviewItem,
    ReviewParseError,
    _load_inputs,
    _write_text_atomic,
    input_problems,
    key_inputs,
    parse_review_file,
    span_fingerprint,
)
from voiceintake.config import Settings, get_settings

VERDICTS_FILE = "verdicts.jsonl"
STATUS_RESOLVED = "resolved"
STATUS_UNRESOLVED = "unresolved"
SOURCE_AGENT_DEFAULT = "agent_default"
SOURCE_USER = "user"
SEVERITY_MINOR = "minor"


@dataclass
class ApplyReviewResult:
    spans: int = 0
    resolved: int = 0
    unresolved: int = 0
    from_agent_default: int = 0
    from_user: int = 0
    unsure_ids: list[str] = field(default_factory=list)
    without_fingerprints: int = 0  # recordings applied without the input check (row 71)


def _load_key(run_dir: Path, run_id: str) -> tuple[dict[str, dict[str, str]], dict[str, Any] | None]:
    """`key.json`'s recordings (recording id to label to model key) and its input fingerprints (None for schema 1);
    `key_invalid` when it is unusable."""
    hint = f"run `vi compare review-files {run_id}`"
    try:
        doc = json.loads((run_dir / KEY_FILE).read_text(encoding="utf-8"))
        recordings = doc["recordings"]
        same_run = doc["run_id"] == run_id
    except OSError, ValueError, KeyError, TypeError:
        raise CompareError(KEY_INVALID, f"{KEY_FILE} is missing or unreadable; {hint}") from None
    if not same_run or not isinstance(recordings, dict):
        raise CompareError(KEY_INVALID, f"{KEY_FILE} is for another run or malformed; {hint}")
    try:
        inputs = key_inputs(doc)
    except ValueError as exc:
        raise CompareError(KEY_INVALID, f"{KEY_FILE}: {exc}; {hint}") from None
    out: dict[str, dict[str, str]] = {}
    for rid, mapping in recordings.items():
        if isinstance(mapping, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in mapping.items()):
            out[rid] = mapping
    return out, inputs


def _key_problem(
    rid: str, labels: Sequence[str], mapping: Mapping[str, str] | None, models: Sequence[str], *, has_spans: bool
) -> str | None:
    """The key must map exactly the file's labels one to one onto the run's models (Copilot round 1, row 69): a stale
    key from before a model was added, or a label table that lost a row, is refused. A file with no reviewable span
    may have no labels."""
    if mapping is None:
        return f"{KEY_FILE}: recording {rid} is missing"
    if (labels or has_spans) and sorted(labels) != sorted(mapping):
        return f"{KEY_FILE}: recording {rid} does not have exactly the labels of its review file"
    values = list(mapping.values())
    if len(set(values)) != len(values) or set(values) != set(models):
        return f"{KEY_FILE}: recording {rid} does not map its labels one to one onto the run's models"
    return None


def _graded_problem(item: ReviewItem) -> str | None:
    missing = [
        name
        for name, value in (
            ("Agent grade", item.agent_grade),
            ("Confidence", item.confidence),
            ("Severity", item.severity if item.kind == CLASS_MATERIAL else "n/a"),
            ("Rationale", item.rationale if item.kind == CLASS_MATERIAL else "n/a"),
            ("Default", item.default),
        )
        if value is None
    ]
    return f"ungraded ({', '.join(missing)} blank)" if missing else None


def _check_file(
    path: Path,
    parsed: ReviewFile,
    records: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, str] | None,
    models: Sequence[str],
) -> list[str]:
    """Problems of one parsed file against its spans and key, as text-free lines."""
    name = path.name
    problems: list[str] = []
    key_problem = _key_problem(parsed.recording_id, parsed.labels, mapping, models, has_spans=bool(records))
    if key_problem:
        problems.append(f"{KEY_INVALID}: {key_problem}")
    classes = {r["id"]: r["class"] for r in records}
    seen = {item.span_id for item in parsed.items}
    problems += [f"{REVIEW_INVALID}: {name} span {sid}: missing from the file" for sid in classes if sid not in seen]
    for item in parsed.items:
        if item.span_id not in classes:
            problems.append(f"{REVIEW_INVALID}: {name} span {item.span_id}: not a reviewable span of the run")
        elif classes[item.span_id] != item.kind:
            problems.append(f"{REVIEW_INVALID}: {name} span {item.span_id}: the file lists it as {item.kind}")
        else:
            graded = _graded_problem(item)
            if graded:
                problems.append(f"{REVIEW_INVALID}: {name} span {item.span_id}: {graded}")
    return problems


def _file_problems(
    path: Path,
    records: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, str] | None,
    models: Sequence[str],
    parsed_files: dict[str, ReviewFile],
) -> list[str]:
    """Problems of one recording's review file; a file without any goes into `parsed_files`."""
    if not path.is_file():
        return [f"{REVIEW_INVALID}: {path.name}: the review file is missing"]
    errors: list[ReviewParseError] = []
    try:
        parsed = parse_review_file(path, errors)  # every independent span problem, not only the first
    except ReviewParseError as exc:
        return [str(exc)]
    if errors:
        key_problem = _key_problem(parsed.recording_id, parsed.labels, mapping, models, has_spans=bool(records))
        return [str(exc) for exc in errors] + ([f"{KEY_INVALID}: {key_problem}"] if key_problem else [])
    found = _check_file(path, parsed, records, mapping, models)
    if not found:
        parsed_files[parsed.recording_id] = parsed
    return found


def _raw_answer(answer: Answer) -> str:
    if answer.kind == ANSWER_LABELS:
        return ", ".join(answer.labels)
    if answer.kind == ANSWER_NONE:
        return f"none: {answer.text}"
    if answer.kind == ANSWER_DEFAULT:
        return ANSWER_DEFAULT
    return "" if answer.kind == ANSWER_BLANK else ANSWER_UNSURE


def _verdict(record: Mapping[str, Any], item: ReviewItem, mapping: Mapping[str, str], checked: bool) -> dict[str, Any]:
    answer = item.answer
    default = item.default or ()
    labels: tuple[str, ...] = ()
    text: str | None = None
    status, source = STATUS_RESOLVED, SOURCE_USER
    if answer.kind == ANSWER_BLANK:
        labels, source = default, SOURCE_AGENT_DEFAULT
    elif answer.kind == ANSWER_DEFAULT:
        labels = default  # reviewed and accepted by the user (row 67)
    elif answer.kind == ANSWER_LABELS:
        labels = answer.labels
    elif answer.kind == ANSWER_NONE:
        text = answer.text
    else:
        status = STATUS_UNRESOLVED
    return {
        "span_id": record["id"],
        "recording_id": record["recording_id"],
        "class": record["class"],
        "tags": list(record.get("tags") or []),
        "status": status,
        "correct_labels": list(labels),
        "correct_models": [mapping[label] for label in labels],
        "correct_text": text,
        "severity": item.severity if item.kind == CLASS_MATERIAL else SEVERITY_MINOR,
        "source": source,
        "agent_grade": [mapping[label] for label in item.agent_grade or ()],
        "agent_confidence": item.confidence,
        "answer": _raw_answer(answer),
        **({"span_sha256": span_fingerprint(record)} if checked else {}),
    }


def execute_apply_review(settings: Settings, run_id: str) -> ApplyReviewResult:
    """Write `verdicts.jsonl` from the run's review files; see the module docstring.

    Raises `CompareError` (exit 2), writing nothing, when an input is unusable or any review file has a problem.
    """
    run_dir, recording_ids, _manifest = _load_run(settings, run_id)
    included, models, by_recording = _load_inputs(run_dir, run_id, recording_ids)
    key, inputs = _load_key(run_dir, run_id)
    review_dir = run_dir / REVIEW_DIRNAME
    problems: list[str] = []
    bad_files = 0
    parsed_files: dict[str, ReviewFile] = {}
    unchecked = 0
    for rid in included:
        found = _file_problems(review_dir / f"{rid}.md", by_recording[rid], key.get(rid), models, parsed_files)
        if inputs is None or rid not in inputs:
            unchecked += 1
        else:
            found += [
                f"{KEY_INVALID}: {KEY_FILE}: recording {rid}: {p}"
                for p in input_problems(inputs[rid], by_recording[rid])
            ]
        problems += found
        bad_files += bool(found)
    if problems:
        code = KEY_INVALID if all(p.startswith(f"{KEY_INVALID}:") for p in problems) else REVIEW_INVALID
        raise CompareError(code, f"{len(problems)} problems in {bad_files} files\n" + "\n".join(problems))

    result = ApplyReviewResult(without_fingerprints=unchecked)
    lines: list[str] = []
    for rid in included:
        items = {item.span_id: item for item in parsed_files[rid].items}
        for record in by_recording[rid]:
            verdict = _verdict(record, items[record["id"]], key[rid], checked=inputs is not None and rid in inputs)
            lines.append(json.dumps(verdict, ensure_ascii=False))
            result.spans += 1
            if verdict["status"] == STATUS_UNRESOLVED:
                result.unresolved += 1
                result.unsure_ids.append(record["id"])
            else:
                result.resolved += 1
            if verdict["source"] == SOURCE_AGENT_DEFAULT:
                result.from_agent_default += 1
            else:
                result.from_user += 1
    _write_text_atomic(run_dir / VERDICTS_FILE, "".join(line + "\n" for line in lines))
    return result


def apply_review_command(
    run: Annotated[str, typer.Argument(help="The run id (the folder under comparisons/).")],
) -> None:
    """Turn the answered review files into verdicts.jsonl (default or user answers mapped to model keys)."""
    try:
        result = execute_apply_review(get_settings(), run)
    except CompareError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from exc
    typer.echo(
        f"apply-review {run}: {result.spans} spans, {result.resolved} resolved, {result.unresolved} unresolved, "
        f"{result.from_agent_default} from agent default, {result.from_user} from user"
        + (
            f", {result.without_fingerprints} recordings without input fingerprints"
            if result.without_fingerprints
            else ""
        )
    )
    if result.unsure_ids:
        for span_id in result.unsure_ids:
            typer.echo(f"unsure {span_id}")
        typer.echo(f"run `vi compare clips {run}` to cut their clips, re-answer those spans, then apply again")
