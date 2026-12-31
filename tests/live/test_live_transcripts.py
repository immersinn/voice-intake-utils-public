# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live stack: transcript files against the API and against the pin rule (UAT M2 steps 3 and 5, and `_superseded/`)."""

import functools
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from voiceintake.compare.sample import BASELINE_MODEL, BASELINE_VERSION
from voiceintake.stt.model_files import pinned_info
from voiceintake.stt.writers import format_timestamp, parse_front_matter

from .stack import MAX_RTF, SUMMARY, SUPERSEDED_DIR, TRANSCRIPTS_DIR, Case, Stack, compose, host_path

pytestmark = pytest.mark.live

FRONT_MATTER_KEYS = frozenset(
    {
        "recording_id",
        "original_name",
        "device_path",
        "recorded_at",
        "duration_s",
        "engine",
        "model",
        "model_version",
        "language",
        "created_at",
    }
)
SEGMENT_LINE = re.compile(r"^\[(?:\d+:)?\d{2}:\d{2}\] ?(.*)$")  # `[MM:SS] text` (`[H:MM:SS]` past an hour)
CHUNK_S = 30  # STT_CHUNK_MAX_S: recordings longer than this are decoded in chunks and must be stitched back
SIDECAR_DURATION_TOLERANCE_S = 0.5


# ------------------------------------------------------------------------------------------------ helpers


@functools.cache
def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@functools.cache
def _sidecar(path: Path) -> dict[str, Any]:
    return json.loads(_text(path))


def _md(case: Case) -> Path:
    return host_path(case.transcript["md_path"])


def _json(case: Case) -> Path:
    return host_path(case.transcript["json_path"])


def _front_matter(case: Case) -> dict[str, Any]:
    try:
        return parse_front_matter(_text(_md(case)))
    except (OSError, ValueError) as exc:
        pytest.fail(f"{case.name}: cannot read the front matter of {_md(case).name}: {exc!r}", pytrace=False)


def _body(text: str) -> list[str]:
    """Non-blank lines after the front matter."""
    lines = text.splitlines()
    return [line for line in lines[lines.index("---", 1) + 1 :] if line.strip()]


def _same_time(left: str | None, right: str | None) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return datetime.fromisoformat(left) == datetime.fromisoformat(right)


def _close(left: float | None, right: float | None, **kwargs: float) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return math.isclose(left, right, **kwargs)


def _report(case: Case, what: str, problems: list[str]) -> None:
    assert not problems, f"{case.name}: {what}:\n  " + "\n  ".join(problems)


# ------------------------------------------------------------------------------------- files and front matter


def test_md_and_json_exist_on_the_host(done_case: Case) -> None:
    transcript = done_case.transcript
    problems = []
    for key, suffix in (("md_path", ".md"), ("json_path", ".json")):
        if not transcript[key]:
            problems.append(f"{key} is empty on a done transcript")
            continue
        path = host_path(transcript[key])
        if path != TRANSCRIPTS_DIR / f"{done_case.recording_id}{suffix}":
            problems.append(f"{key} {transcript[key]} is not transcriptions/<recording_id>{suffix}")
        elif not path.is_file() or path.stat().st_size == 0:
            problems.append(f"{path} is missing or empty")
    _report(done_case, "transcript files", problems)


def test_front_matter_keys_and_values_equal_the_api(done_case: Case) -> None:
    rec, transcript = done_case.recording, done_case.transcript
    front = _front_matter(done_case)
    problems = []
    if set(front) != FRONT_MATTER_KEYS:
        missing, extra = sorted(FRONT_MATTER_KEYS - set(front)), sorted(set(front) - FRONT_MATTER_KEYS)
        problems.append(f"keys differ: missing {missing}, extra {extra}")

    def expect(key: str, actual: Any, expected: Any, same: bool | None = None) -> None:
        if not (actual == expected if same is None else same):
            problems.append(f"{key}: front matter {actual!r}, API {expected!r}")

    expect("recording_id", front.get("recording_id"), rec["id"])
    expect("original_name", front.get("original_name"), rec["original_name"])
    expect("device_path", front.get("device_path"), rec["device_path"])
    expect(
        "recorded_at",
        front.get("recorded_at"),
        rec["recorded_at"],
        _same_time(front.get("recorded_at"), rec["recorded_at"]),
    )
    for source, value in (("recording", rec["duration_s"]), ("transcript", transcript["duration_s"])):
        expect(
            f"duration_s (vs {source})",
            front.get("duration_s"),
            value,
            _close(front.get("duration_s"), value, rel_tol=1e-9, abs_tol=1e-6),
        )
    expect("engine", front.get("engine"), transcript["engine"])
    expect("engine", front.get("engine"), "parakeet")
    expect("model", front.get("model"), transcript["model_name"])
    expect("model_version", front.get("model_version"), transcript["model_version"])
    expect("language", front.get("language"), None)
    expect("language (API)", transcript["language"], None)
    expect(
        "created_at",
        front.get("created_at"),
        transcript["created_at"],
        _same_time(front.get("created_at"), transcript["created_at"]),
    )

    # model_version follows the pin of the model that wrote it: the baked Fluid commit (`rev:` + 16 hex), or, for
    # the int8 Parakeet transcripts from before the switch, `sha256:` + 16 hex of its archive (valid either side of it)
    pinned = {BASELINE_MODEL: BASELINE_VERSION, pinned_info().model_name: pinned_info().model_version}
    if transcript["model_name"] not in pinned:
        problems.append(f"model {transcript['model_name']!r} has no known pin")
    else:
        expect("model_version (pin rule)", front.get("model_version"), pinned[transcript["model_name"]])
    _report(done_case, "front matter differs from the API", problems)


def _configured_identity(api: httpx.Client, stack: Stack) -> tuple[str, str | None, str]:
    """(model_name, model_version or None, where it came from): the worker's identity from /api/health when the API
    reports one, else `STT_MODEL` alone (an older stack has no `worker` key; the name is the whole identity there)."""
    health = api.get("/api/health").json()
    if "worker" in health:  # a stack with the worker status: its identity, never a weaker name-only comparison
        worker = health["worker"] or {}
        state, stt_state = worker.get("state"), worker.get("stt_state")
        if (
            state != "ok"
            or stt_state != "ready"
            or not (worker.get("stt_model_name") and worker.get("stt_model_version"))
        ):
            pytest.fail(
                f"/api/health worker is {state!r} / {stt_state!r}, identity {worker.get('stt_model_name')!r} "
                f"{worker.get('stt_model_version')!r}: wait until it is `ok` and `ready` with a model identity "
                "(runbook step 3), then run the suite again",
                pytrace=False,
            )
        # `ready` already means the worker accepted STT_MODEL (it refuses another with `config_error`, design row 38).
        return worker["stt_model_name"], worker["stt_model_version"], "/api/health worker"
    return stack.config["STT_MODEL"], None, "STT_MODEL (the API reports no worker identity)"


def test_all_done_transcripts_use_the_configured_model(stack: Stack, api: httpx.Client) -> None:
    """Every done transcript of a recording that should have one (verified or archived, not discarded) was made by the
    configured model. Discarded recordings may keep an outdated `done` transcript (design D2)."""
    name, version, source = _configured_identity(api, stack)
    cohort = {r["id"] for r in stack.eligible if r["discarded_at"] is None}
    other = [
        f"{c.name}: {c.transcript['model_name']} {c.transcript['model_version']}"
        for c in stack.with_status("done")
        if c.recording_id in cohort
        and (c.transcript["model_name"] != name or (version is not None and c.transcript["model_version"] != version))
    ]
    assert not other, f"done transcripts not made with the configured model {name} {version} ({source}):\n  " + (
        "\n  ".join(other)
    )


# ------------------------------------------------------------------------------------ body, segments, stitching


def test_body_lines_match_the_sidecar_and_the_api(done_case: Case) -> None:
    rec, transcript = done_case.recording, done_case.transcript
    sidecar = _sidecar(_json(done_case))
    segments = sidecar["segments"]
    body = _body(_text(_md(done_case)))
    problems = []

    if not body or body[0] != f"# {rec['original_name']}":
        problems.append("the first body line is not the '# <original_name>' heading")
    lines = body[1:]
    if len(lines) != len(segments):
        problems.append(f"{len(lines)} timestamped lines in the .md, {len(segments)} segments in the .json")
    if len(transcript["segments"]) != len(segments):
        problems.append(f"{len(transcript['segments'])} segments from the API, {len(segments)} in the .json")
    for n, (line, seg) in enumerate(zip(lines, segments, strict=False), 1):
        match = SEGMENT_LINE.match(line)
        stamp = format_timestamp(seg["start"])
        if match is None:
            problems.append(f"line {n} is not '[MM:SS] text'")
        elif not line.startswith(stamp):
            problems.append(f"line {n} timestamp is not {stamp} (segment start {seg['start']})")
        elif match.group(1) != " ".join(seg["text"].split()):
            problems.append(f"line {n} text differs from the .json segment")
    api_segments = [(s["start"], s["end"], s["text"]) for s in transcript["segments"]]
    sidecar_segments = [(s["start"], s["end"], s["text"]) for s in segments]
    if api_segments != sidecar_segments:
        first = next((i for i, (a, b) in enumerate(zip(api_segments, sidecar_segments, strict=False)) if a != b), None)
        where = "lengths differ" if first is None else f"first difference at index {first}"
        problems.append(f"API segments differ from the .json ({where})")
    # the sidecar's own header agrees with the API
    for key, expected in (
        ("recording_id", rec["id"]),
        ("engine", transcript["engine"]),
        ("model", transcript["model_name"]),
        ("model_version", transcript["model_version"]),
        ("language", None),
    ):
        if sidecar.get(key) != expected:
            problems.append(f".json {key} {sidecar.get(key)!r}, API {expected!r}")
    if not _close(sidecar.get("duration_s"), rec["duration_s"], abs_tol=SIDECAR_DURATION_TOLERANCE_S):
        problems.append(f".json duration_s {sidecar.get('duration_s')}, recording {rec['duration_s']}")
    if any(not seg.get("words") for seg in segments):
        problems.append("a .json segment has no word timings")
    _report(done_case, "transcript body", problems)


def test_segments_run_forward_and_cover_the_recording(done_case: Case) -> None:
    duration = done_case.transcript["duration_s"]
    segments = _sidecar(_json(done_case))["segments"]
    problems = []
    if not segments:
        problems.append(f"no segments for a {duration} s recording")
    starts = [seg["start"] for seg in segments]
    if any(later < earlier for earlier, later in zip(starts, starts[1:], strict=False)):
        problems.append("segment starts are not non-decreasing")
    if any(seg["end"] < seg["start"] for seg in segments):
        problems.append("a segment ends before it starts")
    if segments and segments[-1]["end"] > duration + 1:
        problems.append(
            f"last segment ends at {segments[-1]['end']:.1f} s, past the recording's {duration:.1f} s + 1 s"
        )
    if duration > CHUNK_S and not any(start > CHUNK_S for start in starts):
        problems.append(
            f"no segment starts after {CHUNK_S} s in a {duration:.1f} s recording: chunks were not stitched"
        )
    _report(done_case, "segment timeline", problems)


# --------------------------------------------------------------------------------------------------- speed


def test_rtf_is_below_one_and_matches_processing_time(done_case: Case) -> None:
    transcript = done_case.transcript
    rtf, processing, duration = transcript["rtf"], transcript["processing_s"], transcript["duration_s"]
    problems = []
    if rtf is None or processing is None or not duration:
        problems.append(f"rtf {rtf}, processing_s {processing}, duration_s {duration}: a value is missing")
    else:
        if rtf >= MAX_RTF:
            problems.append(
                f"rtf {rtf:.3f} is not below {MAX_RTF} (processing {processing:.1f} s for {duration:.1f} s of audio; "
                "VI_LIVE_MAX_RTF)"
            )
        if not math.isclose(rtf, processing / duration, rel_tol=1e-3):
            problems.append(f"rtf {rtf} != processing_s / duration_s = {processing / duration}")
    _report(done_case, "speed", problems)


def test_speed_summary(stack: Stack) -> None:
    done = [
        c
        for c in stack.with_status("done")
        if c.transcript["rtf"] is not None and c.transcript["processing_s"] is not None and c.transcript["duration_s"]
    ]
    assert done, "no done transcript with rtf, processing_s and duration_s (test_rtf_is_below_one_... names them)"
    slowest = max(done, key=lambda c: c.transcript["rtf"] or 0.0)
    longest = max(done, key=lambda c: c.transcript["duration_s"] or 0.0)
    audio = sum(c.transcript["duration_s"] or 0.0 for c in done)
    spent = sum(c.transcript["processing_s"] or 0.0 for c in done)

    def describe(case: Case) -> str:
        t = case.transcript
        return f"{case.name} ({t['duration_s']:.1f} s audio, {t['processing_s']:.1f} s processing, RTF {t['rtf']:.3f})"

    line = (
        f"{len(done)} transcripts, {audio:.0f} s of audio in {spent:.0f} s (RTF {spent / audio:.3f}); "
        f"slowest RTF {describe(slowest)}; longest recording {describe(longest)}"
    )
    print(line)
    SUMMARY.append(line)


# ------------------------------------------------------------------------------------------ _superseded/


def _loose_front_matter(text: str) -> dict[str, str]:
    """`key: value` lines between two `---` lines. The imported v1 files are hand-written, not JSON-valued."""
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        raise ValueError("no opening ---")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise ValueError("front matter is not closed") from None
    out: dict[str, str] = {}
    for number, line in enumerate(lines[1:end], 2):
        key, sep, value = line.partition(": ")
        if not sep or not key.strip():
            raise ValueError(f"line {number} is not 'key: value'")
        out[key] = value
    return out


def _switch_copy_problems(transcript: dict[str, Any], md: Path) -> list[str]:
    """The files a model switch keeps (D3 step 2): the .json copy beside the .md, and both name the old row's model.
    The backfilled v1 rows have no json_path and a hand-written .md, so they never get here."""
    problems = []
    json_file = host_path(transcript["json_path"])
    if json_file.parent != SUPERSEDED_DIR:
        problems.append(f"{json_file} is not directly under transcriptions/_superseded/")
    if not json_file.is_file() or json_file.stat().st_size == 0:
        problems.append(f"{json_file} is missing or empty")
    else:
        try:
            data = json.loads(_text(json_file))
        except ValueError as exc:
            problems.append(f"{json_file.name} is not valid JSON: {exc}")
        else:
            problems += _names_the_model("json", data.get("model"), data.get("model_version"), transcript)
            if md.is_file():
                lines = sum(1 for line in _text(md).splitlines() if SEGMENT_LINE.match(line))
                segments = len(data.get("segments") or [])
                if lines != segments:
                    problems.append(f"{md.name} has {lines} '[MM:SS] text' lines, its .json {segments} segments")
    if md.is_file():
        try:
            front = parse_front_matter(_text(md))
        except ValueError as exc:
            problems.append(f"{md.name}: front matter not parseable as the writer's: {exc}")
        else:
            problems += _names_the_model("md front matter", front.get("model"), front.get("model_version"), transcript)
    return problems


def _names_the_model(where: str, model: Any, version: Any, transcript: dict[str, Any]) -> list[str]:
    if (model, version) == (transcript["model_name"], transcript["model_version"]):
        return []
    return [
        f"{where} names {model!r} {version!r}, the row {transcript['model_name']!r} {transcript['model_version']!r}"
    ]


# The backfill's hand-made imports (transfer/backfill.py): every other superseded row was replaced by a model switch.
BACKFILL_MODEL = "small.en"


def test_superseded_file_is_intact(superseded_case: Case, stack: Stack) -> None:
    transcript = superseded_case.transcript
    problems = []
    if not transcript["md_path"]:
        pytest.fail(f"{superseded_case.name}: superseded transcript has no md_path", pytrace=False)
    path = host_path(transcript["md_path"])
    if path.parent != SUPERSEDED_DIR:
        problems.append(f"{path} is not directly under transcriptions/_superseded/")
    if not path.is_file() or path.stat().st_size == 0:
        problems.append(f"{path} is missing or empty")
    else:
        text = _text(path)
        try:
            front = _loose_front_matter(text)
        except ValueError as exc:
            problems.append(f"front matter not parseable: {exc}")
        else:
            if not front:
                problems.append("front matter is empty")
        # A hand-made backfill v1 file always has text; a switched-out copy has as many lines as its .json has segments
        # (none for a silent recording), checked in _switch_copy_problems.
        backfill = transcript["model_name"] == BACKFILL_MODEL
        if backfill and not any(SEGMENT_LINE.match(line) for line in text.splitlines()):
            problems.append("no '[MM:SS] text' line in the body")
    if transcript["model_name"] != BACKFILL_MODEL:  # superseded by a model switch (D3): the .json copy and the model
        if transcript.get("json_path"):
            problems += _switch_copy_problems(transcript, path)
        else:
            problems.append("superseded by a model switch, but json_path is null: the .json copy is not recorded")
    newer = [c for c in stack.with_status("done") if c.recording_id == superseded_case.recording_id]
    if not newer or not all(c.transcript["version"] > transcript["version"] for c in newer):
        problems.append("the recording has no done transcript with a higher version")
    _report(superseded_case, "superseded file", problems)


def test_superseded_folder_holds_exactly_the_superseded_rows(stack: Stack) -> None:
    expected = {
        host_path(c.transcript[key])
        for c in stack.with_status("superseded")
        for key in ("md_path", "json_path")  # a model switch keeps both; the backfilled v1 rows have no json
        if c.transcript.get(key)
    }
    on_disk = {p for p in SUPERSEDED_DIR.glob("*") if p.name != ".gitkeep"} if SUPERSEDED_DIR.is_dir() else set()
    assert on_disk == expected, (
        f"files not in the database: {sorted(p.name for p in on_disk - expected)}; "
        f"superseded rows without a file: {sorted(p.name for p in expected - on_disk)}"
    )


def test_transcriptions_folder_has_no_stray_files(stack: Stack) -> None:
    expected: set[Path] = set()
    for case in stack.with_status("done"):
        expected |= {TRANSCRIPTS_DIR / f"{case.recording_id}.md", TRANSCRIPTS_DIR / f"{case.recording_id}.json"}
    in_flight = {c.recording_id for c in stack.with_status("running")}
    on_disk = {
        p
        for p in TRANSCRIPTS_DIR.iterdir()
        if p.is_file()
        and p.name != ".gitkeep"
        and not (p.name.startswith(".") and p.name.endswith(".tmp"))  # the writer's atomic-write temp files
        and p.stem not in in_flight  # a job that is still finishing
    }
    names = {c.recording_id: c.name for c in stack.cases}
    assert on_disk == expected, (
        f"files without a done transcript: {sorted(p.name for p in on_disk - expected)}; "
        f"done transcripts without a file: {sorted(names.get(p.stem, p.name) for p in expected - on_disk)}"
    )


# Two read-only queries (module constants, no user input). The reason text itself is never selected: ids only.
# A backfilled row's reason is fixed text; a switch's names the row's own model and version, then the new ones
# (worker/transcribe.py). `to_jsonb(transcripts)` reads the column by name so the query also parses on a database
# from before the column exists (the first query says whether it does).
HAS_REASON_COLUMN_SQL = (
    "SELECT count(*) FROM information_schema.columns "
    "WHERE table_name = 'transcripts' AND column_name = 'supersede_reason'"
)
BAD_REASON_SQL = (
    "SELECT id FROM transcripts WHERE status = 'superseded' AND ("
    "to_jsonb(transcripts)->>'supersede_reason' IS NULL "
    "OR NOT (to_jsonb(transcripts)->>'supersede_reason' LIKE 'imported by backfill: %' "
    "OR (starts_with(to_jsonb(transcripts)->>'supersede_reason', "
    "'model switch: ' || model_name || ' ' || coalesce(model_version, 'None') || ' -> ') "
    "AND to_jsonb(transcripts)->>'supersede_reason' LIKE '% -> % %'))) ORDER BY id"
)


def test_every_superseded_row_has_a_valid_reason(stack: Stack, compose_ready: None) -> None:
    """D3: `supersede_reason` is not in the API, so one read-only psql query through the postgres container."""
    proc = compose(
        "exec",
        "-T",
        "-e",
        "PGOPTIONS=-c default_transaction_read_only=on",
        "postgres",
        "sh",
        "-c",
        'psql -tA -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1" -c "$2"',
        "sh",
        HAS_REASON_COLUMN_SQL,
        BAD_REASON_SQL,
    )
    assert proc.returncode == 0, f"the read-only reason query failed (exit {proc.returncode}); stderr has no row data"
    lines = proc.stdout.split()
    if not lines or lines[0] != "1":
        reason = "transcripts.supersede_reason does not exist yet (the stack runs code from before the switch)"
        SUMMARY.append(f"test_live_transcripts.py: superseded reasons not checked, {reason}")
        pytest.skip(reason)
    bad = lines[1:]
    assert not bad, f"{len(bad)} superseded transcript(s) with a missing or unknown supersede_reason, ids: {bad}"
