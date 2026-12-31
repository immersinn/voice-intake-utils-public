# SPDX-License-Identifier: AGPL-3.0-or-later
"""Transfer run orchestration: lock, discover, hash, dedup, copy, verify, archive, ledger (design D9, D10; task 4.4)."""

import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from voiceintake import metrics
from voiceintake.config import Settings
from voiceintake.db.enums import (
    ArchiveOutcome,
    CopyOutcome,
    ErrorCode,
    JobKind,
    RecordingOrigin,
    RecordingStatus,
    TranscriptStatus,
    TransferRunStatus,
    Trigger,
)
from voiceintake.db.models import Recording, Transcript, TransferItem, TransferRun
from voiceintake.db.queue import enqueue
from voiceintake.telemetry import ATTR_RECORDING_ID, current_trace_id, get_tracer, record_error
from voiceintake.transcript_files import inside, set_front_matter_device_path
from voiceintake.transfer import copy as copying
from voiceintake.transfer.archive import archive_file
from voiceintake.transfer.device import DeviceInfo, DiscoveredFile, discover
from voiceintake.transfer.manifest import write_manifest

log = logging.getLogger(__name__)

_DONE = (RecordingStatus.verified.value, RecordingStatus.archived.value)


@contextmanager
def device_lock(engine: Engine, device_id: str) -> Iterator[bool]:
    """Session-level advisory lock on a dedicated connection, held for the whole run (design D9, D10d)."""
    conn = engine.connect()
    try:
        got = bool(conn.execute(text("SELECT pg_try_advisory_lock(hashtext(:d))"), {"d": device_id}).scalar_one())
        conn.commit()
        try:
            yield got
        finally:
            if got:
                try:
                    conn.execute(text("SELECT pg_advisory_unlock(hashtext(:d))"), {"d": device_id})
                    conn.commit()
                except SQLAlchemyError:  # pragma: no cover -- defensive: the lock dies with a lost connection
                    conn.invalidate()
    finally:
        conn.close()


def _fail_item(
    session: Session, item: TransferItem, recording: Recording | None, code: ErrorCode, exc: BaseException
) -> TransferItem:
    """Record a failed copy: item (and recording, when it exists) carry the error; one commit."""
    item.copy_outcome = CopyOutcome.failed.value
    item.archive_outcome = ArchiveOutcome.not_attempted.value
    item.error_code = code.value
    item.error_message = str(exc)
    if recording is not None:
        recording.status = RecordingStatus.failed.value
        recording.error_code = code.value
        item.recording_id = recording.id
    session.add(item)
    session.commit()
    metrics.transfer_files.add(1, {"outcome": CopyOutcome.failed.value})
    metrics.transfer_failures.add(1, {"error_code": code.value})
    log.warning("transfer failed for %s: %s (%s)", item.device_path, code.value, exc)
    return item


def _process_file(
    session: Session, run: TransferRun, device: DeviceInfo, f: DiscoveredFile, settings: Settings
) -> TransferItem:
    item = TransferItem(
        run_id=run.id,
        device_path=f.device_path,
        copy_outcome=CopyOutcome.failed.value,
        archive_outcome=ArchiveOutcome.not_attempted.value,
    )
    with get_tracer(__name__).start_as_current_span("transfer.file") as span:
        span.set_attribute("vi.device_path", f.device_path)
        with get_tracer(__name__).start_as_current_span("transfer.hash") as hash_span:
            try:
                sha, size = copying.sha256_file(f.path)
            except OSError as exc:
                code = copying.classify_oserror(exc, device.root)
                record_error(hash_span, code.value, exc)
                return _fail_item(session, item, None, code, exc)

        ext = f.path.suffix.lower().lstrip(".")
        existing = session.scalars(select(Recording).where(Recording.sha256 == sha)).one_or_none()
        if existing is not None and existing.status in _DONE:
            rec, outcome = existing, CopyOutcome.duplicate
        else:
            rec, outcome = _prepare_recording(session, existing, f, sha, size, ext, settings)
            span.set_attribute(ATTR_RECORDING_ID, str(rec.id))
            failure = _copy_and_verify(session, item, rec, f, device, sha, size)
            if failure is not None:
                return failure
        span.set_attribute(ATTR_RECORDING_ID, str(rec.id))
        item.recording_id = rec.id
        item.copy_outcome = outcome.value
        _archive(session, item, rec, f, device, ext, settings)
        session.add(item)
        session.commit()
        metrics.transfer_files.add(1, {"outcome": outcome.value})
        return item


def _prepare_recording(
    session: Session,
    existing: Recording | None,
    f: DiscoveredFile,
    sha: str,
    size: int,
    ext: str,
    settings: Settings,
) -> tuple[Recording, CopyOutcome]:
    """Insert a `discovered` row, or reuse a `failed` / stale `discovered` one (the retry rule of design D7)."""
    if existing is None:
        rid = uuid.uuid7()
        rec = Recording(
            id=rid,
            sha256=sha,
            size_bytes=size,
            original_name=f.original_name,
            source_folder=f.source_folder,
            device_path=f.device_path,
            raw_path=str(Path(settings.RAW_DATA_DIR) / f"{rid}.{ext}"),
            recorded_at=f.recorded_at,
            origin=RecordingOrigin.device.value,
            status=RecordingStatus.discovered.value,
            trace_id=current_trace_id(),
        )
        outcome = CopyOutcome.copied
    else:
        rec = existing
        rec.status = RecordingStatus.discovered.value
        rec.error_code = None
        rec.size_bytes = size
        rec.device_path = f.device_path
        rec.trace_id = current_trace_id()
        outcome = CopyOutcome.retried
    session.add(rec)
    session.commit()
    return rec, outcome


def _copy_and_verify(
    session: Session, item: TransferItem, rec: Recording, f: DiscoveredFile, device: DeviceInfo, sha: str, size: int
) -> TransferItem | None:
    """Copy into raw-data and verify; returns the failed item, or None when the recording is now `verified`."""
    final = Path(rec.raw_path)
    tmp = final.parent / f".{rec.id}.tmp"
    with get_tracer(__name__).start_as_current_span("transfer.copy") as copy_span:
        copy_span.set_attribute(ATTR_RECORDING_ID, str(rec.id))
        try:
            copying.copy_atomic(f.path, tmp, final)
        except OSError as exc:
            code = copying.classify_oserror(exc, device.root)
            record_error(copy_span, code.value, exc)
            return _fail_item(session, item, rec, code, exc)

    with get_tracer(__name__).start_as_current_span("transfer.verify") as verify_span:
        verify_span.set_attribute(ATTR_RECORDING_ID, str(rec.id))
        try:
            got_sha, got_size = copying.sha256_file(final)
        except OSError as exc:
            record_error(verify_span, ErrorCode.io_error.value, exc)
            return _fail_item(session, item, rec, ErrorCode.io_error, exc)
        if (got_sha, got_size) != (sha, size):
            final.unlink(missing_ok=True)
            exc = ValueError(f"verify mismatch: expected {sha} ({size} bytes), got {got_sha} ({got_size} bytes)")
            record_error(verify_span, ErrorCode.verify_mismatch.value, exc)
            return _fail_item(session, item, rec, ErrorCode.verify_mismatch, exc)

    now = datetime.now(UTC)
    rec.status = RecordingStatus.verified.value
    rec.pulled_at = now
    rec.verified_at = now
    rec.error_code = None
    session.add(rec)
    enqueue(session, JobKind.transcribe, rec.id)
    session.commit()
    return None


def _archive(
    session: Session,
    item: TransferItem,
    rec: Recording,
    f: DiscoveredFile,
    device: DeviceInfo,
    ext: str,
    settings: Settings,
) -> None:
    duplicate = rec.archive_path is not None
    with get_tracer(__name__).start_as_current_span("transfer.archive") as span:
        span.set_attribute(ATTR_RECORDING_ID, str(rec.id))
        try:
            archive_path = archive_file(f.path, device.root, rec.id, ext, duplicate=duplicate)
        except OSError as exc:
            record_error(span, ErrorCode.archive_error.value, exc)
            item.archive_outcome = ArchiveOutcome.archive_failed.value
            item.error_code = ErrorCode.archive_error.value
            item.error_message = str(exc)
            if not duplicate:
                rec.archive_error = str(exc)
            metrics.transfer_failures.add(1, {"error_code": ErrorCode.archive_error.value})
            log.warning("archive failed for %s: %s", f.device_path, exc)
            return
    item.archive_outcome = ArchiveOutcome.archived.value
    item.archive_path = archive_path
    if not duplicate:
        rec.status = RecordingStatus.archived.value
        rec.archived_at = datetime.now(UTC)
        rec.archive_path = archive_path
        rec.archive_error = None
        if rec.device_path is None:
            rec.device_path = f.device_path
            _sync_transcript_device_path(session, rec, settings)


def _sync_transcript_device_path(session: Session, rec: Recording, settings: Settings) -> None:
    """A recording that was transcribed before the recorder held it (a backfill) gets its `device_path` now: rewrite the
    done transcript's front matter so it equals the database again. Never fails the transfer.

    The flush takes the recording's row lock, which the transcribe job also holds from its read of `device_path` to its
    commit, so the two never interleave: a job already writing finishes first (and this finds its `done` transcript);
    one starting later reads the new value.

    The rewrite happens before the transfer's commit on purpose, so it stays under that lock. If the commit then fails,
    the file is ahead of the database until the next transfer, which finds the duplicate again and sets `device_path`
    again."""
    session.flush()
    try:
        md_path = session.scalar(
            select(Transcript.md_path).where(
                Transcript.recording_id == rec.id, Transcript.status == TranscriptStatus.done.value
            )
        )
        if md_path is None:
            return
        path = inside(settings.TRANSCRIPTS_DIR, md_path)
        if path is None:
            raise FileNotFoundError("the transcript file is missing or outside the transcripts folder")
        set_front_matter_device_path(path, rec.device_path)
    except (OSError, ValueError) as exc:
        log.warning("could not update the front matter of the transcript of %s: %s", rec.id, type(exc).__name__)


@dataclass(frozen=True)
class _Outcome:
    """Plain snapshot of a processed item, safe to read after a session rollback."""

    copy_outcome: str
    archive_outcome: str
    error_code: str | None

    @classmethod
    def of(cls, item: TransferItem) -> _Outcome:
        return cls(item.copy_outcome, item.archive_outcome, item.error_code)


def _final_status(
    items: list[_Outcome], abort: ErrorCode | None, db_error: bool, discovery_error: bool
) -> tuple[TransferRunStatus, str | None]:
    if abort is not None:
        return TransferRunStatus.aborted, abort.value
    if db_error:
        return TransferRunStatus.failed, ErrorCode.db_error.value
    if discovery_error:
        return TransferRunStatus.failed, ErrorCode.io_error.value
    failed = sum(i.copy_outcome == CopyOutcome.failed.value for i in items)
    archive_failed = sum(i.archive_outcome == ArchiveOutcome.archive_failed.value for i in items)
    if items and failed == len(items):
        return TransferRunStatus.failed, None
    if failed or archive_failed:
        return TransferRunStatus.partial, None
    return TransferRunStatus.succeeded, None


def _execute(session: Session, device: DeviceInfo, trigger: Trigger, settings: Settings) -> TransferRun:
    session.execute(
        update(TransferRun)
        .where(TransferRun.device_id == device.device_id, TransferRun.status == TransferRunStatus.running.value)
        .values(
            status=TransferRunStatus.aborted.value, ended_at=datetime.now(UTC), error_code=ErrorCode.stale_run.value
        )
    )
    run = TransferRun(
        device_label=device.label,
        device_id=device.device_id,
        trigger=trigger.value,
        status=TransferRunStatus.running.value,
        trace_id=current_trace_id(),
    )
    session.add(run)
    session.commit()

    raw_dir = Path(settings.RAW_DATA_DIR)
    raw_dir.mkdir(parents=True, exist_ok=True)
    copying.sweep_tmp(raw_dir)

    items: list[_Outcome] = []
    discovered = 0
    abort: ErrorCode | None = None
    db_error = discovery_error = False
    try:
        try:
            files = discover(device, settings)
        except OSError as exc:
            code = copying.classify_oserror(exc, device.root)
            log.error("discovery failed: %s (%s)", code.value, exc)
            files = []
            if code is ErrorCode.device_removed:
                abort = code
            else:
                discovery_error = True
        discovered = len(files)
        for f in files:
            item = _Outcome.of(_process_file(session, run, device, f, settings))
            items.append(item)
            if item.error_code == ErrorCode.device_removed.value:
                abort = ErrorCode.device_removed
                break
    except SQLAlchemyError:
        log.exception("database error during the transfer run")
        session.rollback()
        db_error = True

    status, error_code = _final_status(items, abort, db_error, discovery_error)
    run.discovered = discovered
    run.status = status.value
    run.error_code = error_code
    run.copied = sum(i.copy_outcome in (CopyOutcome.copied.value, CopyOutcome.retried.value) for i in items)
    run.duplicates = sum(i.copy_outcome == CopyOutcome.duplicate.value for i in items)
    run.failed = sum(i.copy_outcome == CopyOutcome.failed.value for i in items)
    run.archived = sum(i.archive_outcome == ArchiveOutcome.archived.value for i in items)
    run.archive_failed = sum(i.archive_outcome == ArchiveOutcome.archive_failed.value for i in items)
    run.ended_at = datetime.now(UTC)
    session.add(run)
    session.commit()
    try:
        write_manifest(session, raw_dir)
    except OSError, SQLAlchemyError:
        log.exception("could not rewrite the manifest")
    return run


def run_transfer(
    device: DeviceInfo, *, trigger: Trigger, settings: Settings, session_factory: sessionmaker[Session]
) -> TransferRun | None:
    """One transfer run; None when another run holds the device lock ("run in progress")."""
    engine: Engine = session_factory.kw["bind"]
    with device_lock(engine, device.device_id) as locked:
        if not locked:
            return None
        with get_tracer(__name__).start_as_current_span("transfer.run") as span, session_factory() as session:
            run = _execute(session, device, trigger, settings)
            if run.error_code:
                span.set_attribute("vi.error_code", run.error_code)
            return run
