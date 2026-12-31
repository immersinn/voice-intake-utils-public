# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi compare sample`: draw the recordings a comparison run covers (design D3, spec "Recording population").

It runs in the `cli` service because the review state is in the database. It reads inside a read-only transaction and
writes only `comparisons/<run_id>/sample.json`, which holds ids, hashes, durations, recorder file names and counts, and
no transcript text (ADR-0016). `load_sample` is the reader `vi compare run` uses.

Source of model identity: the `transcripts` row (latest `done` version of the recording) decides, and the JSON sidecar
must agree (`model`, `model_version`); a recording whose sidecar disagrees, or is absent, does not qualify. This module
imports no compare-extra library (it runs in the production image).
"""

import hashlib
import json
import os
import random
import tempfile
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import typer
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from voiceintake.compare import paths
from voiceintake.compare.errors import NO_BASELINE, NO_COMPARISONS_DIR, RUN_NOT_FOUND, CompareError
from voiceintake.config import Settings, get_settings
from voiceintake.db.enums import ReviewAction, TranscriptStatus
from voiceintake.db.models import Recording, Review, TagSuggestion, Transcript
from voiceintake.db.session import get_session_factory
from voiceintake.stt.writers import parse_front_matter

SCHEMA_VERSION = 1
DEFAULT_LIMIT = 20
BASELINE_MODEL = "nvidia/parakeet-tdt-0.6b-v3"
BASELINE_ENGINE = "parakeet"
# The int8 Parakeet of the baseline transcripts (`sha256:` + 16 hex of its archive); production no longer ships it.
BASELINE_VERSION = "sha256:1495e91b59d7fc53"
FAKE = "fake"
GROUP_REVIEWED = (
    "reviewed"  # not discarded, current assignment from a review of a suggestion on the baseline transcript
)
GROUP_OTHER = "other"  # not discarded, anything else
GROUP_DISCARDED = "discarded"  # `discarded_at` set
GROUPS = (GROUP_REVIEWED, GROUP_OTHER, GROUP_DISCARDED)


class SampleInvalid(ValueError):
    """`sample.json` is missing a field or has a wrong type. The message never contains transcript text."""


def baseline_identity() -> tuple[str, str]:
    """(`model_name`, `model_version`) of the baseline: the pinned production Parakeet, as the engine records it."""
    return BASELINE_MODEL, BASELINE_VERSION


@dataclass(frozen=True)
class SampleRecording:
    recording_id: str
    audio_file: str  # relative to raw-data/
    audio_sha256: str
    duration_s: float
    original_name: str
    group: str


@dataclass(frozen=True)
class Sample:
    schema_version: int
    run_id: str
    created_at: str
    baseline_model_name: str
    baseline_model_version: str
    baseline_engine: str
    limit: int
    explicit_recordings: bool
    seed: int
    group_counts: dict[str, dict[str, int]]  # group -> {"qualifying": n, "sampled": n}
    qualifying: int
    left_out_other_model: int
    recordings: tuple[SampleRecording, ...]


@dataclass(frozen=True)
class _Candidate:
    recording_id: uuid.UUID
    audio: Path
    duration_s: float
    original_name: str
    group: str


def _fail(code: str, message: str) -> CompareError:
    return CompareError(code, message)


def _seed(run_id: uuid.UUID) -> int:
    return run_id.int & (2**64 - 1)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    return data if isinstance(data, dict) else None


def _original_name(md_path: Path, fallback: str) -> str:
    try:
        name = parse_front_matter(md_path.read_text(encoding="utf-8")).get("original_name")
    except OSError, ValueError:
        return fallback
    return name if isinstance(name, str) and name else fallback


def _audio_file(raw_dir: Path, recording_id: uuid.UUID) -> Path | None:
    return next((p for p in sorted(raw_dir.glob(f"{recording_id}.*")) if p.is_file()), None)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _latest_done(session: Session) -> dict[uuid.UUID, Transcript]:
    rows = session.scalars(
        select(Transcript)
        .where(Transcript.status == TranscriptStatus.done.value)
        .order_by(Transcript.recording_id, Transcript.version, Transcript.created_at)
    ).all()
    return {row.recording_id: row for row in rows}  # the last (highest version) row of a recording wins


def _is_reviewed(session: Session, recording: Recording, transcript: Transcript) -> bool:
    """The current assignment comes from a live, non-discard review of a suggestion made from `transcript`."""
    if recording.assigned_review_id is None:
        return False
    review = session.get(Review, recording.assigned_review_id)
    if review is None or review.undone_at is not None or review.action == ReviewAction.discard.value:
        return False
    suggestion = session.get(TagSuggestion, review.suggestion_id)
    return suggestion is not None and suggestion.transcript_id == transcript.id


def _candidates(session: Session, settings: Settings) -> tuple[list[_Candidate], int]:
    """Every qualifying recording sorted by id, and the count left out for another production model."""
    name, version = baseline_identity()
    raw_dir = Path(settings.RAW_DATA_DIR)
    transcripts_dir = Path(settings.TRANSCRIPTS_DIR)
    found: list[_Candidate] = []
    other_model = 0
    done = _latest_done(session)
    recordings = session.scalars(select(Recording).where(Recording.id.in_(list(done))).order_by(Recording.id)).all()
    for recording in recordings:
        transcript = done[recording.id]
        if FAKE in (transcript.engine, transcript.model_name):
            continue
        if (transcript.model_name, transcript.model_version) != (name, version):
            other_model += 1
            continue
        sidecar = _read_json(transcripts_dir / f"{recording.id}.json")
        audio = _audio_file(raw_dir, recording.id)
        duration = sidecar.get("duration_s") if sidecar else None
        if (
            sidecar is None
            or audio is None
            or (sidecar.get("model"), sidecar.get("model_version")) != (name, version)
            or not isinstance(duration, (int, float))
            or isinstance(duration, bool)
        ):
            continue
        if recording.discarded_at is not None:
            group = GROUP_DISCARDED
        elif _is_reviewed(session, recording, transcript):
            group = GROUP_REVIEWED
        else:
            group = GROUP_OTHER
        original = _original_name(transcripts_dir / f"{recording.id}.md", recording.original_name)
        found.append(_Candidate(recording.id, audio, float(duration), original, group))
    return found, other_model


def draw_sample(
    session: Session,
    settings: Settings,
    run_id: uuid.UUID,
    *,
    limit: int = DEFAULT_LIMIT,
    recordings: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    """The `sample.json` content for `run_id`: deterministic for the same run id and the same database state.

    Expects a session in a read-only transaction (`read_only_session`). Raises `CompareError` `no_baseline_transcript`
    when a named recording does not qualify.
    """
    candidates, other_model = _candidates(session, settings)
    seed = _seed(run_id)
    by_group: dict[str, list[_Candidate]] = defaultdict(list)
    for candidate in candidates:
        by_group[candidate.group].append(candidate)
    rng = random.Random(seed)  # noqa: S311 -- a reproducible draw, not security
    ordered: list[_Candidate] = []
    for group in GROUPS:
        members = by_group[group]  # already sorted by id
        rng.shuffle(members)
        ordered.extend(members)
    if recordings:
        index = {c.recording_id: c for c in candidates}
        missing = [str(r) for r in dict.fromkeys(recordings) if r not in index]
        if missing:
            raise _fail(NO_BASELINE, "no baseline transcript for recording " + ", ".join(missing))
        sampled = [index[r] for r in dict.fromkeys(recordings)]
    else:
        sampled = ordered[:limit]
    name, version = baseline_identity()
    raw_dir = Path(settings.RAW_DATA_DIR)
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": str(run_id),
        "created_at": datetime.now(UTC).isoformat(),
        "baseline": {"model_name": name, "model_version": version, "engine": BASELINE_ENGINE},
        "limit": limit,
        "explicit_recordings": bool(recordings),
        "seed": seed,
        "groups": {
            g: {"qualifying": len(by_group[g]), "sampled": sum(1 for c in sampled if c.group == g)} for g in GROUPS
        },
        "qualifying": len(candidates),
        "left_out_other_model": other_model,
        "recordings": [
            {
                "recording_id": str(c.recording_id),
                "audio_file": c.audio.relative_to(raw_dir).as_posix(),
                "audio_sha256": _sha256(c.audio),
                "duration_s": c.duration_s,
                "original_name": c.original_name,
                "group": c.group,
            }
            for c in sampled
        ],
    }


def write_sample(root: Path, run_id: uuid.UUID, content: dict[str, Any]) -> Path:
    """Create `root/<run_id>/` and write `sample.json` atomically (temp file, then rename)."""
    run_dir = paths.run_dir(root, str(run_id))
    run_dir.mkdir()
    target = run_dir / paths.SAMPLE_FILE
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=run_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(content, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        run_dir.rmdir()
        raise
    return target


def read_only_session(session: Session) -> Session:
    """Make the session's transaction read-only; it must be the first statement of the transaction."""
    session.execute(text("SET TRANSACTION READ ONLY"))
    return session


def _need(data: dict[str, Any], key: str, kind: type | tuple[type, ...]) -> Any:
    value = data.get(key)
    if not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool):
        raise SampleInvalid(f"sample.json: field {key!r} is missing or has the wrong type")
    return value


def load_sample(path: Path) -> Sample:
    """Read and validate a `sample.json`. `CompareError` `run_not_found` when absent, `SampleInvalid` when malformed."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise _fail(RUN_NOT_FOUND, f"no {paths.SAMPLE_FILE} at {path}") from None
    except (OSError, ValueError) as exc:
        raise SampleInvalid(f"{paths.SAMPLE_FILE} cannot be read: {type(exc).__name__}") from None
    if not isinstance(data, dict):
        raise SampleInvalid(f"{paths.SAMPLE_FILE} is not a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise SampleInvalid(f"{paths.SAMPLE_FILE}: unsupported schema_version")
    baseline = _need(data, "baseline", dict)
    groups = _need(data, "groups", dict)
    counts: dict[str, dict[str, int]] = {}
    for group in GROUPS:
        entry = groups.get(group)
        if not isinstance(entry, dict):
            raise SampleInvalid(f"sample.json: group {group!r} is missing")
        counts[group] = {k: _need(entry, k, int) for k in ("qualifying", "sampled")}
    recordings: list[SampleRecording] = []
    for item in _need(data, "recordings", list):
        if not isinstance(item, dict) or item.get("group") not in GROUPS:
            raise SampleInvalid("sample.json: a recording entry is malformed")
        try:
            uuid.UUID(_need(item, "recording_id", str))
        except ValueError:
            raise SampleInvalid("sample.json: a recording id is not a UUID") from None
        recordings.append(
            SampleRecording(
                recording_id=item["recording_id"],
                audio_file=_need(item, "audio_file", str),
                audio_sha256=_need(item, "audio_sha256", str),
                duration_s=float(_need(item, "duration_s", (int, float))),
                original_name=_need(item, "original_name", str),
                group=item["group"],
            )
        )
    return Sample(
        schema_version=SCHEMA_VERSION,
        run_id=_need(data, "run_id", str),
        created_at=_need(data, "created_at", str),
        baseline_model_name=_need(baseline, "model_name", str),
        baseline_model_version=_need(baseline, "model_version", str),
        baseline_engine=_need(baseline, "engine", str),
        limit=_need(data, "limit", int),
        explicit_recordings=_need(data, "explicit_recordings", bool),
        seed=_need(data, "seed", int),
        group_counts=counts,
        qualifying=_need(data, "qualifying", int),
        left_out_other_model=_need(data, "left_out_other_model", int),
        recordings=tuple(recordings),
    )


def run_sample(settings: Settings, *, limit: int, recordings: list[uuid.UUID] | None) -> Path:
    """Draw and write one sample; returns the written `sample.json`. Writes nothing when it raises."""
    root = paths.comparisons_root(settings.RAW_DATA_DIR)
    if not root.is_dir():
        raise _fail(NO_COMPARISONS_DIR, f"the comparisons directory {root} does not exist (not mounted)")
    run_id = uuid.uuid7()
    with get_session_factory(settings.database_url)() as session:
        try:
            content = draw_sample(read_only_session(session), settings, run_id, limit=limit, recordings=recordings)
        finally:
            session.rollback()
    return write_sample(root, run_id, content)


def sample_command(
    limit: Annotated[int, typer.Option("--limit", min=1, help="Most recordings to sample.")] = DEFAULT_LIMIT,
    recording: Annotated[
        list[uuid.UUID] | None,
        typer.Option("--recording", help="Use this recording instead of a draw (repeatable)."),
    ] = None,
) -> None:
    """Draw the sample of recordings a comparison run covers and write comparisons/<run_id>/sample.json."""
    try:
        target = run_sample(get_settings(), limit=limit, recordings=recording)
    except CompareError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from exc
    typer.echo(f"run id: {target.parent.name}")
    typer.echo(f"sample: {target}")
