# SPDX-License-Identifier: AGPL-3.0-or-later
"""One-time import of existing audio files and transcripts (design Migration Plan; task 4.6)."""

import logging
import shutil
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from voiceintake.config import Settings
from voiceintake.db.enums import JobKind, RecordingOrigin, RecordingStatus, TranscriptStatus
from voiceintake.db.models import Recording, Transcript
from voiceintake.db.queue import enqueue
from voiceintake.telemetry import ATTR_RECORDING_ID, current_trace_id, get_tracer
from voiceintake.transfer.copy import sha256_file
from voiceintake.transfer.device import parse_recorded_at
from voiceintake.transfer.manifest import write_manifest

log = logging.getLogger(__name__)

SUPERSEDED_DIR = "_superseded"
# Equal to migration 0007's BACKFILL_REASON (a test holds the two together): why the imported v1 is `superseded`.
BACKFILL_REASON = "imported by backfill: faster-whisper small.en"


@dataclass
class BackfillResult:
    registered: int = 0
    skipped: int = 0
    transcripts_imported: int = 0


def _import_transcript(
    session: Session, rec: Recording, original_stem: str, settings: Settings
) -> tuple[Path, Path] | None:
    """Import `<stem>.md` as the superseded v1; returns (source, target) of the move so a failed commit can undo it."""
    source = Path(settings.TRANSCRIPTS_DIR) / f"{original_stem}.md"
    if not source.is_file():
        return None
    target_dir = Path(settings.TRANSCRIPTS_DIR) / SUPERSEDED_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{rec.id}.v1.md"
    shutil.move(source, target)
    session.add(
        Transcript(
            recording_id=rec.id,
            version=1,
            status=TranscriptStatus.superseded.value,
            engine="faster-whisper",
            model_name="small.en",
            model_version=None,
            md_path=str(target),
            supersede_reason=BACKFILL_REASON,
        )
    )
    return source, target


def run_backfill(directory: Path, *, settings: Settings, session_factory: sessionmaker[Session]) -> BackfillResult:
    """Register every audio file in `directory` as a `backfill` recording; idempotent by content hash."""
    result = BackfillResult()
    raw_dir = Path(settings.RAW_DATA_DIR)
    raw_dir.mkdir(parents=True, exist_ok=True)
    extensions = {f".{e}" for e in settings.audio_extensions}
    in_place = directory.resolve() == raw_dir.resolve()
    with get_tracer(__name__).start_as_current_span("backfill.run"), session_factory() as session:
        for path in sorted(directory.iterdir()):
            if not path.is_file() or path.suffix.lower() not in extensions:
                continue
            sha, size = sha256_file(path)
            if session.scalars(select(Recording.id).where(Recording.sha256 == sha)).first() is not None:
                result.skipped += 1
                continue
            rid = uuid.uuid7()
            ext = path.suffix.lower().lstrip(".")
            dest = raw_dir / f"{rid}.{ext}"
            now = datetime.now(UTC)
            # Everything that can fail without touching files is computed before the first move.
            rec = Recording(
                id=rid,
                sha256=sha,
                size_bytes=size,
                original_name=path.name,
                source_folder=None,
                device_path=None,
                raw_path=str(dest),
                recorded_at=parse_recorded_at(path.name, settings.TZ),
                origin=RecordingOrigin.backfill.value,
                status=RecordingStatus.verified.value,
                pulled_at=now,
                verified_at=now,
                trace_id=current_trace_id(),
            )
            moves: list[tuple[Path, Path]] = []
            try:
                # Move the audio as late as possible; the compensating moves below cover every failure after it.
                if in_place:
                    path.rename(dest)
                else:
                    shutil.move(path, dest)
                moves.append((path, dest))
                session.add(rec)
                session.flush()
                imported = _import_transcript(session, rec, path.stem, settings)
                if imported is not None:
                    moves.append(imported)
                    result.transcripts_imported += 1
                enqueue(session, JobKind.transcribe, rid)
                session.commit()
            except Exception:
                # Put the files back under their original names so a rerun sees them again (no orphaned <uuid> files).
                session.rollback()
                for original, moved in reversed(moves):
                    shutil.move(moved, original)
                raise
            log.info("backfilled %s as %s", path.name, rid, extra={ATTR_RECORDING_ID.replace(".", "_"): str(rid)})
            result.registered += 1
        write_manifest(session, raw_dir)
    return result
