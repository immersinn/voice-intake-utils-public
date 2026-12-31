# SPDX-License-Identifier: AGPL-3.0-or-later
"""The transcribe job (task 6.3): claim, transcribe, write files, record the result, queue tagging (design D8, D11)."""

import json
import logging
import os
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from sqlalchemy import ColumnElement, exists, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from voiceintake import metrics
from voiceintake.config import Settings
from voiceintake.db.enums import ErrorCode, JobKind, JobStatus, TranscriptStatus
from voiceintake.db.models import Job, Recording, Transcript
from voiceintake.db.queue import (
    Heartbeat,
    StaleClaim,
    claim,
    complete,
    defer,
    enqueue,
    fail,
    fail_or_requeue,
    lock_claim,
)
from voiceintake.stt.engine import DecodeError, ModelInfo, SttEngine, TranscriptMeta
from voiceintake.stt.writers import parse_front_matter, transcript_paths, write_transcript
from voiceintake.telemetry import (
    ATTR_STT_AUDIO_SECONDS,
    ATTR_STT_MODEL,
    ATTR_TRANSCRIPT_REPLACED_VERSION,
    current_trace_id,
    get_tracer,
    record_error,
)

log = logging.getLogger(__name__)
SessionFactory = sessionmaker[Session]
Claimed = tuple[int, int, uuid.UUID, uuid.UUID]  # job id, attempts, recording id, claim token


SUPERSEDED_DIR = "_superseded"  # under the transcripts folder; the backfill's folder and naming (design D3)


class SwitchError(Exception):
    """A re-transcription cannot replace the old files safely. The message never holds transcript text."""


def has_done_transcript(recording_id: object) -> ColumnElement[bool]:
    """EXISTS: the recording has a `done` transcript, whichever model made it (the `--pending` sweep's rule)."""
    return exists().where(Transcript.recording_id == recording_id, Transcript.status == TranscriptStatus.done.value)


def has_current_transcript(recording_id: object, identity: ModelInfo) -> ColumnElement[bool]:
    """EXISTS: the recording has a `done` transcript made by `identity` (`model_name` and `model_version`): a current
    one. The one place for the rule (design D2, row 14); the worker passes its engine's info, the CLI and API
    `stt.model_files.configured_identity(settings)`."""
    return exists().where(
        Transcript.recording_id == recording_id,
        Transcript.status == TranscriptStatus.done.value,
        Transcript.model_name == identity.model_name,
        Transcript.model_version.is_not_distinct_from(identity.model_version),
    )


def _claim(factory: SessionFactory, settings: Settings) -> Claimed | None:
    with factory() as session:
        job = claim(session, JobKind.transcribe, lease_s=settings.JOB_LEASE_S)
        if job is None:
            return None
        if job.claim_token is None:  # pragma: no cover -- claim always assigns a token
            raise RuntimeError("claimed job has no claim token")
        return job.id, job.attempts, job.recording_id, job.claim_token


def _stamp_trace(session: Session, job_id: int) -> None:
    trace_id = current_trace_id()
    if trace_id is not None:
        session.execute(update(Job).where(Job.id == job_id).values(trace_id=trace_id))


def _start_transcript(
    session: Session, recording_id: uuid.UUID, job_id: int, attempts: int, claim_token: uuid.UUID, engine: SttEngine
) -> uuid.UUID | None:
    """Insert the `running` transcript; None if there is nothing to do: the recording's `done` transcript is current,
    or it is discarded and already has a `done` one (a first transcription of a discarded recording still runs)."""
    lock_claim(session, job_id, attempts, claim_token)
    _stamp_trace(session, job_id)
    if session.scalar(select(has_current_transcript(recording_id, engine.info))):
        return None
    discarded = session.scalar(select(Recording.discarded_at).where(Recording.id == recording_id)) is not None
    if discarded and session.scalar(select(has_done_transcript(recording_id))):
        return None
    # a dead earlier attempt the reaper has not seen yet
    session.execute(
        update(Transcript)
        .where(Transcript.recording_id == recording_id, Transcript.status == TranscriptStatus.running.value)
        .values(status=TranscriptStatus.failed.value, error_code=ErrorCode.lease_expired.value)
    )
    version = (
        session.scalar(select(func.max(Transcript.version)).where(Transcript.recording_id == recording_id)) or 0
    ) + 1
    info = engine.info
    transcript = Transcript(
        recording_id=recording_id,
        version=version,
        status=TranscriptStatus.running.value,
        engine=info.engine,
        model_name=info.model_name,
        model_version=info.model_version,
        trace_id=current_trace_id(),
    )
    session.add(transcript)
    session.flush()
    return transcript.id


def _error_code(exc: Exception) -> ErrorCode:
    if isinstance(exc, DecodeError):
        return ErrorCode.decode_error
    if isinstance(exc, OSError):
        return ErrorCode.io_error
    return ErrorCode.transcribe_error


def _record_failure(
    factory: SessionFactory,
    job: Claimed,
    transcript_id: uuid.UUID | None,
    code: ErrorCode,
    message: str,
    *,
    retry: bool,
) -> None:
    job_id, attempts, _, claim_token = job
    with factory() as session:
        if retry:
            fail_or_requeue(session, job_id, attempts, code, message, claim_token=claim_token)
        else:
            fail(session, job_id, attempts, code, message, claim_token=claim_token)
        if transcript_id is not None:
            session.execute(
                update(Transcript)
                .where(Transcript.id == transcript_id, Transcript.status == TranscriptStatus.running.value)
                .values(status=TranscriptStatus.failed.value, error_code=code.value)
            )
        session.commit()
    metrics.jobs_failed.add(1, {"kind": JobKind.transcribe.value, "error_code": code.value})


def _front_matter_names(md: Path, old: Transcript) -> bool:
    try:
        meta = parse_front_matter(md.read_text(encoding="utf-8"))
    except ValueError, UnicodeDecodeError:  # a JSON error is a ValueError
        return False
    return meta.get("model") == old.model_name and meta.get("model_version") == old.model_version


def _json_names(path: Path, old: Transcript) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data["model"] == old.model_name and data["model_version"] == old.model_version
    except ValueError, KeyError, TypeError, UnicodeDecodeError:
        return False


def _copy_through_temp(source: Path, dest: Path) -> None:
    """Copy `source` to `dest` through a temporary name and a rename, so a `dest` that exists is complete."""
    fd, tmp = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent)
    os.close(fd)
    try:
        shutil.copyfile(source, tmp)
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _keep_old_files(old: Transcript, transcripts_dir: Path, recording_id: uuid.UUID) -> list[tuple[Path, Path, bool]]:
    """Step 2 of the switch: the old row's files as `_superseded/<id>.v<N>.md|json`; returns (copy, live file,
    created by this call) per file. A copy that exists is kept (it is the original, left by a crashed attempt) and
    must name the old row's model, else `SwitchError` and nothing is touched."""
    target_dir = transcripts_dir / SUPERSEDED_DIR
    plan = [
        (target_dir / f"{recording_id}.v{old.version}.md", transcripts_dir / f"{recording_id}.md", _front_matter_names),
        (target_dir / f"{recording_id}.v{old.version}.json", transcripts_dir / f"{recording_id}.json", _json_names),
    ]
    for copy, _, names in plan:  # validate every existing copy before creating any
        if copy.exists() and not names(copy, old):
            raise SwitchError("an existing superseded copy does not name the replaced transcript's model")
    target_dir.mkdir(parents=True, exist_ok=True)
    made: list[tuple[Path, Path, bool]] = []
    try:
        for copy, live, _ in plan:
            created = not copy.exists()
            if created:
                _copy_through_temp(live, copy)
            made.append((copy, live, created))
    except BaseException:
        for copy, _, created in made:
            if created:
                copy.unlink(missing_ok=True)
        raise
    return made


def _drop_new_copies(kept: list[tuple[Path, Path, bool]]) -> None:
    """Undo step 2 alone when the live files were never replaced: remove the `_superseded/` copies this attempt made."""
    for copy, _, created in kept:
        if created:
            with suppress(OSError):
                copy.unlink()


def _restore_old_files(kept: list[tuple[Path, Path, bool]]) -> None:
    """Undo a failed switch: the originals back over `<id>.md` and `.json`; copies this attempt made are removed.

    A copy whose original could not be put back stays in `_superseded/` (it may be the only copy of the old text; the
    retry keeps and reuses it), and every copy stays if any restore failed."""
    restored = True
    for copy, live, _ in kept:
        try:
            _copy_through_temp(copy, live)
        except OSError as exc:
            restored = False
            log.error("could not restore %s from its superseded copy, which is kept: %s", live.name, type(exc).__name__)
    if not restored:
        return
    for copy, _, created in kept:
        if created:
            with suppress(OSError):
                copy.unlink()


def _finish(
    factory: SessionFactory,
    job: Claimed,
    transcript_id: uuid.UUID,
    engine: SttEngine,
    transcripts_dir: Path,
    audio: Path,
    claim_token: uuid.UUID,
) -> tuple[float, float, int | None]:
    """Transcribe and record the result; returns (processing_s, audio_s, replaced version or None)."""
    job_id, attempts, recording_id, _ = job
    started = time.monotonic()
    result = engine.transcribe(audio)
    processing_s = time.monotonic() - started
    with factory() as session:
        # lock the job row first: a reaped worker must not write files; the reaper skips the locked row
        lock_claim(session, job_id, attempts, claim_token)
        # and lock the recording row until the commit: a transfer filling `device_path` waits here, then rewrites these
        # files' front matter, or runs first and this read sees its value (round 15 Q3); readers of the files wait too
        recording = session.get_one(Recording, recording_id, with_for_update=True)
        transcript = session.get_one(Transcript, transcript_id)
        info = engine.info
        meta = TranscriptMeta(
            recording_id=recording_id,
            original_name=recording.original_name,
            device_path=recording.device_path,
            recorded_at=recording.recorded_at,
            duration_s=result.duration_s,
            engine=info.engine,
            model=info.model_name,
            model_version=info.model_version,
            language=result.language,
            created_at=transcript.created_at,
        )
        # 1. the outdated `done` row, locked (D3)
        old = session.scalars(
            select(Transcript)
            .where(Transcript.recording_id == recording_id, Transcript.status == TranscriptStatus.done.value)
            .with_for_update()
        ).first()
        replaced = old.version if old is not None else None
        kept: list[tuple[Path, Path, bool]] = []
        md_path, json_path = transcript_paths(transcripts_dir, recording_id)
        published = False
        committing = False
        try:
            if old is not None:
                kept = _keep_old_files(old, transcripts_dir, recording_id)  # 2
            complete(session, job_id, attempts, claim_token)
            if old is not None:  # 4. old row superseded before the new one is done (one partial unique index each)
                old.supersede_reason = (
                    f"model switch: {old.model_name} {old.model_version} -> {info.model_name} {info.model_version}"
                )
                old.status = TranscriptStatus.superseded.value
                old.md_path, old.json_path = str(kept[0][0]), str(kept[1][0])
                session.flush()
            transcript.status = TranscriptStatus.done.value
            transcript.md_path = str(md_path)
            transcript.json_path = str(json_path)
            transcript.language = result.language
            transcript.processing_s = processing_s
            transcript.rtf = processing_s / result.duration_s if result.duration_s > 0 else None
            recording.duration_s = result.duration_s
            # a queued tag job of the recording follows the new transcript (the queue keeps one active job per
            # recording); a running one is left to the tag worker, which sees its transcript replaced (D4)
            session.execute(
                update(Job)
                .where(
                    Job.recording_id == recording_id,
                    Job.kind == JobKind.tag.value,
                    Job.status == JobStatus.queued.value,
                )
                .values(transcript_id=transcript_id)
            )
            enqueue(session, JobKind.tag, recording_id, transcript_id=transcript_id)
            # every write reaches the database before a file is published: a failed flush rolls the transaction back
            # and releases the recording lock at once, so it must fail while the old files are still the live ones
            # (Copilot on PR 53); after the files only the COMMIT is left
            session.flush()
            published = (
                True  # from here the new files may be on disk; with no old row, nothing else lives at these paths
            )
            write_transcript(transcripts_dir, meta, result)  # 3
            committing = True
            session.commit()
        except BaseException as exc:

            def undo() -> None:
                _undo_files(old is not None, published, kept, (md_path, json_path))

            if committing:
                # the COMMIT raised, but the server may have committed (a lost reply): ask the database before any
                # file moves (Copilot on PR 52)
                with suppress(Exception):
                    session.rollback()
                if _settle_failed_commit(factory, recording_id, transcript_id, undo) and isinstance(exc, Exception):
                    return processing_s, result.duration_s, replaced
                raise
            # the files go back while the recording row is still locked: the rollback releases it, and a reader or tag
            # worker waiting on it must find the old text under the old row (Copilot on PR 52)
            try:
                undo()
            finally:
                session.rollback()
            raise
    return processing_s, result.duration_s, replaced


def _undo_files(had_old: bool, published: bool, kept: list[tuple[Path, Path, bool]], paths: tuple[Path, Path]) -> None:
    """Put the files back as they were before this attempt, once the switch is known not to be recorded."""
    if had_old and published:
        # the originals go back; the files of a result that was never recorded must not stay
        _restore_old_files(kept)
    elif had_old:
        # nothing was published, so the live files are still the originals; a failed flush has already released the
        # lock, and a transfer may have rewritten them since: only this attempt's copies go
        _drop_new_copies(kept)
    elif published:
        for path in paths:
            with suppress(OSError):
                path.unlink()


def _settle_failed_commit(
    factory: SessionFactory, recording_id: uuid.UUID, transcript_id: uuid.UUID, undo: Callable[[], None]
) -> bool:
    """After a COMMIT that raised: True if the switch was recorded anyway (the files stay as they are).

    A fresh session takes a share lock on the recording, which waits until the failed transaction has ended on the
    server, then reads the new transcript's status. Not recorded: the files are put back under that lock, so a transfer
    cannot rewrite them in between. If the database cannot be asked, both versions stay on disk and the error is logged
    for a person to reconcile; the job is retried or reaped as for any failure.
    """
    with factory() as check:
        try:
            check.get_one(Recording, recording_id, with_for_update={"read": True})
            status = check.scalar(select(Transcript.status).where(Transcript.id == transcript_id))
        except Exception as exc:
            log.error(
                "could not tell whether the switch of %s was recorded; both versions are kept: %s",
                recording_id,
                type(exc).__name__,
            )
            return False
        if status == TranscriptStatus.done.value:
            log.warning("the commit of %s reported an error but the switch is recorded; files kept", recording_id)
            return True
        undo()
        check.rollback()
        return False


def process_one(factory: SessionFactory, engine: SttEngine, settings: Settings, *, transcripts_dir: Path) -> bool:
    """Claim and run one transcribe job. True if a job was handled."""
    job = _claim(factory, settings)
    if job is None:
        return False
    job_id, attempts, recording_id, claim_token = job
    model = engine.info.model_name
    with get_tracer(__name__).start_as_current_span("transcribe.job") as span:
        span.set_attribute(ATTR_STT_MODEL, model)
        transcript_id: uuid.UUID | None = None
        try:
            with Heartbeat(
                factory,
                job_id,
                attempts,
                settings.JOB_LEASE_S,
                settings.JOB_HEARTBEAT_S,
                claim_token=claim_token,
            ):
                with factory() as session:
                    transcript_id = _start_transcript(session, recording_id, job_id, attempts, claim_token, engine)
                    if transcript_id is None:
                        complete(session, job_id, attempts, claim_token)
                    session.commit()
                if transcript_id is None:
                    return True
                with factory() as session:
                    raw_path = session.get_one(Recording, recording_id).raw_path
                audio = Path(raw_path).resolve()  # the stored path is never trusted (security finding F13)
                if not audio.is_relative_to(Path(settings.RAW_DATA_DIR).resolve()):
                    raise OSError("the recording's audio path is outside the raw-data folder")
                processing_s, audio_s, replaced = _finish(
                    factory, job, transcript_id, engine, transcripts_dir, audio, claim_token
                )
        except StaleClaim:
            log.warning("job %s was reaped and reclaimed; dropping its result", job_id)
        except Exception as exc:
            code = _error_code(exc)
            log.warning("transcribe job %s failed: %s: %s", job_id, code.value, exc)
            record_error(span, code.value, exc)
            try:
                _record_failure(factory, job, transcript_id, code, str(exc), retry=code is not ErrorCode.decode_error)
            except StaleClaim:
                log.warning("job %s was reaped and reclaimed; dropping its failure", job_id)
        else:
            span.set_attribute(ATTR_STT_AUDIO_SECONDS, audio_s)
            if replaced is not None:
                span.set_attribute(ATTR_TRANSCRIPT_REPLACED_VERSION, replaced)
            attrs = {ATTR_STT_MODEL: model}
            metrics.stt_audio_seconds.add(audio_s, attrs)
            if audio_s > 0:
                metrics.stt_rtf.record(processing_s / audio_s, attrs)
    return True


def fail_without_engine(
    factory: SessionFactory,
    settings: Settings,
    reason: str,
    *,
    code: ErrorCode = ErrorCode.model_download_failed,
    delay_s: float = 60,
) -> bool:
    """No engine: defer one transcribe job (attempt given back) so the status page shows why without exhausting it."""
    job = _claim(factory, settings)
    if job is None:
        return False
    job_id, attempts, _, claim_token = job
    with get_tracer(__name__).start_as_current_span("transcribe.job") as span:
        record_error(span, code.value)
        try:
            with factory() as session:
                defer(session, job_id, attempts, code, reason, delay_s, claim_token)
                session.commit()
        except StaleClaim:
            log.warning("job %s was reaped and reclaimed", job_id)
    # a deferral is not a failure: it is not counted in vi.jobs.failed
    return True
