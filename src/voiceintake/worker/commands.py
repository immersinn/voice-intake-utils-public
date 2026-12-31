# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vi transcribe` (task 6.4) and `vi tag` (task 7.7): queue transcription and tagging jobs. The worker runs them."""

import logging
import uuid
from typing import Annotated

import typer
from sqlalchemy import ColumnElement, Select, and_, exists, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from voiceintake.config import get_settings
from voiceintake.db.enums import ErrorCode, JobKind, JobStatus, RecordingStatus, SuggestionStatus, TranscriptStatus
from voiceintake.db.models import Job, Recording, TagSuggestion, Transcript
from voiceintake.db.queue import enqueue, retry
from voiceintake.db.session import get_session_factory
from voiceintake.stt.engine import ModelInfo
from voiceintake.stt.model_files import configured_identity
from voiceintake.telemetry import SERVICE_CLI, init_telemetry, shutdown_telemetry
from voiceintake.worker.transcribe import has_current_transcript, has_done_transcript

log = logging.getLogger(__name__)
_ELIGIBLE = (RecordingStatus.verified.value, RecordingStatus.archived.value)
_ACTIVE = (JobStatus.queued.value, JobStatus.running.value)


def _sweep(session: Session) -> tuple[int, int]:
    """Queue eligible recordings that have no transcribe job at all; return (queued, skipped because failed).

    A recording with a `done` transcript of any model is left alone: the sweep ignores outdated transcripts (D2)."""
    any_job = exists().where(Job.recording_id == Recording.id, Job.kind == JobKind.transcribe.value)
    active_job = exists().where(
        Job.recording_id == Recording.id, Job.kind == JobKind.transcribe.value, Job.status.in_(_ACTIVE)
    )
    eligible = select(Recording.id).where(Recording.status.in_(_ELIGIBLE), ~has_done_transcript(Recording.id))
    ids = session.scalars(eligible.where(~any_job).order_by(Recording.id)).all()
    failed = session.scalar(select(func.count()).select_from(eligible.where(any_job, ~active_job).subquery())) or 0
    for recording_id in ids:
        enqueue(session, JobKind.transcribe, recording_id)
    session.commit()
    return len(ids), failed


def _outdated_sweep(session: Session, identity: ModelInfo) -> tuple[int, int, int]:
    """Queue a job for every eligible, non-discarded recording whose `done` transcript is outdated and that has no
    queued or running `transcribe` job; return (queued, skipped as discarded, skipped as already queued)."""
    outdated = select(Recording.id).where(
        Recording.status.in_(_ELIGIBLE),
        has_done_transcript(Recording.id),
        ~has_current_transcript(Recording.id, identity),
    )
    active_job = exists().where(
        Job.recording_id == Recording.id, Job.kind == JobKind.transcribe.value, Job.status.in_(_ACTIVE)
    )
    live = outdated.where(Recording.discarded_at.is_(None))
    discarded = _count_ids(session, outdated.where(Recording.discarded_at.is_not(None)))
    already = _count_ids(session, live.where(active_job))
    ids = session.scalars(live.where(~active_job).order_by(Recording.id)).all()
    for recording_id in ids:
        enqueue(session, JobKind.transcribe, recording_id)
    session.commit()
    return len(ids), discarded, already


def _count_ids(session: Session, query: Select[uuid.UUID]) -> int:
    return session.scalar(select(func.count()).select_from(query.subquery())) or 0


def _one(session: Session, recording_id: uuid.UUID, identity: ModelInfo) -> tuple[int, str]:
    recording = session.get(Recording, recording_id)
    if recording is None:
        return 1, f"recording {recording_id} not found"
    if session.scalar(select(has_current_transcript(recording_id, identity))):
        return 2, f"recording {recording_id} is already transcribed with the configured model"
    if recording.discarded_at is not None and session.scalar(select(has_done_transcript(recording_id))):
        return 2, f"recording {recording_id} is discarded; discarded recordings are not re-transcribed"
    if recording.status not in _ELIGIBLE:
        return (
            2,
            f"recording {recording_id} is {recording.status}; only verified or archived recordings are transcribed",
        )
    job = session.scalars(
        select(Job)
        .where(Job.recording_id == recording_id, Job.kind == JobKind.transcribe.value)
        .order_by(Job.id.desc())
        .limit(1)
        .with_for_update()
    ).first()
    if job is not None and job.status in _ACTIVE:
        return 0, f"recording {recording_id} is already queued"
    if job is not None and job.status == JobStatus.failed.value:
        retry(session, job.id)
        session.commit()
        return 0, f"recording {recording_id}: failed job re-queued"
    enqueue(session, JobKind.transcribe, recording_id)
    session.commit()
    return 0, f"recording {recording_id}: queued"


def transcribe(
    pending: Annotated[
        bool, typer.Option("--pending", help="Queue every eligible recording that has no transcribe job.")
    ] = False,
    recording: Annotated[
        uuid.UUID | None,
        typer.Option("--recording", help="Queue or retry transcription of one recording (also an outdated one)."),
    ] = None,
    outdated: Annotated[
        bool,
        typer.Option("--outdated", help="Queue every recording whose transcript was made by another model."),
    ] = False,
) -> None:
    """Queue transcription: sweep missed recordings, re-transcribe outdated ones, or retry one."""
    if [pending, recording is not None, outdated].count(True) != 1:
        typer.echo("give exactly one of --pending, --recording ID or --outdated", err=True)
        raise typer.Exit(code=2)
    settings = get_settings()
    init_telemetry(SERVICE_CLI, settings)
    try:
        try:
            with get_session_factory()() as session:
                if pending:
                    queued, failed = _sweep(session)
                    typer.echo(f"queued {queued} recording(s) for transcription")
                    if failed:
                        typer.echo(f"skipped {failed} failed recording(s); retry each with --recording ID")
                    return
                identity = configured_identity(settings)
                if outdated:
                    queued, discarded, already = _outdated_sweep(session, identity)
                    typer.echo(f"queued {queued} recording(s) for transcription")
                    if discarded:
                        typer.echo(f"skipped {discarded} discarded recording(s)")
                    if already:
                        typer.echo(f"skipped {already} recording(s) already queued or running")
                    return
                assert recording is not None  # noqa: S101 -- narrowed by the check above
                code, message = _one(session, recording, identity)
        except SQLAlchemyError as exc:
            log.error("db_error: database unreachable: %s", exc)
            typer.echo(f"{ErrorCode.db_error.value}: database unreachable: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(message, err=code != 0)
        raise typer.Exit(code=code)
    finally:
        shutdown_telemetry()


# --------------------------------------------------------------------------- vi tag


def _done_transcripts() -> Select[uuid.UUID, uuid.UUID]:
    """(transcript id, recording id) of every `done` transcript whose recording is not discarded."""
    return (
        select(Transcript.id, Transcript.recording_id)
        .join(Recording, Recording.id == Transcript.recording_id)
        .where(Transcript.status == TranscriptStatus.done.value, Recording.discarded_at.is_(None))
    )


def _tag_jobs(*conditions: ColumnElement[bool]) -> ColumnElement[bool]:
    """EXISTS: the transcript's recording has a `tag` job (matching `conditions`), whichever transcript it is for."""
    return exists().where(Job.recording_id == Transcript.recording_id, Job.kind == JobKind.tag.value, *conditions)


def _of_this_transcript() -> ColumnElement[bool]:
    """A `tag` job's own transcript is `Transcript`: it names it, or it names none (then it is for the recording's
    `done` transcript, which `Transcript` is when the query is restricted to done transcripts)."""
    return and_(
        Job.kind == JobKind.tag.value,
        or_(
            Job.transcript_id == Transcript.id,
            and_(Job.transcript_id.is_(None), Job.recording_id == Transcript.recording_id),
        ),
    )


def _count(session: Session, targets: Select[uuid.UUID, uuid.UUID]) -> int:
    return session.scalar(select(func.count()).select_from(targets.subquery())) or 0


def _tag_sweep(session: Session) -> tuple[int, int]:
    """Queue done transcripts that have no tag job of their own and no pending suggestion; return (queued, skipped
    because their latest tag job failed).

    The test is per transcript: a new done transcript is swept even if the recording once had a tag job for an older
    one. A recording whose tag job is still queued or running is left for the next sweep, because a second job for it
    cannot be queued (`enqueue` hands back the active one).
    """
    no_pending = ~exists().where(
        TagSuggestion.transcript_id == Transcript.id, TagSuggestion.status == SuggestionStatus.pending.value
    )
    has_job = exists().where(_of_this_transcript())
    latest_failed = (
        select(Job.status).where(_of_this_transcript()).order_by(Job.id.desc()).limit(1).scalar_subquery()
        == JobStatus.failed.value
    )
    targets = _done_transcripts().where(no_pending)
    rows = session.execute(targets.where(~has_job, ~_tag_jobs(Job.status.in_(_ACTIVE))).order_by(Transcript.id)).all()
    failed = _count(session, targets.where(has_job, latest_failed))
    for transcript_id, recording_id in rows:
        enqueue(session, JobKind.tag, recording_id, transcript_id=transcript_id)
    session.commit()
    return len(rows), failed


def _tag_all(session: Session, *, pending_only: bool) -> tuple[int, int]:
    """Queue every done transcript (with `pending_only`: only those of recordings without a category assignment);
    return (queued, already queued or running). A failed earlier job does not stop a new one."""
    targets = _done_transcripts()
    if pending_only:
        targets = targets.where(Recording.category_id.is_(None))
    active = _tag_jobs(Job.status.in_(_ACTIVE))
    rows = session.execute(targets.where(~active).order_by(Transcript.id)).all()
    already = _count(session, targets.where(active))
    for transcript_id, recording_id in rows:
        enqueue(session, JobKind.tag, recording_id, transcript_id=transcript_id)
    session.commit()
    return len(rows), already


def _tag_one(session: Session, transcript_id: uuid.UUID) -> tuple[int, str]:
    transcript = session.get(Transcript, transcript_id)
    if transcript is None:
        return 1, f"transcript {transcript_id} not found"
    if transcript.status != TranscriptStatus.done.value:
        return 2, f"transcript {transcript_id} is {transcript.status}; only done transcripts are tagged"
    recording = session.get_one(Recording, transcript.recording_id)
    if recording.discarded_at is not None:
        return 2, f"recording {recording.id} is discarded; discarded recordings are not tagged"
    job = session.scalars(
        select(Job)
        .where(Job.recording_id == recording.id, Job.kind == JobKind.tag.value)
        .order_by(Job.id.desc())
        .limit(1)
        .with_for_update()
    ).first()
    if job is not None and job.status in _ACTIVE:
        return 0, f"transcript {transcript_id} is already queued"
    if job is not None and job.status == JobStatus.failed.value and job.transcript_id in (None, transcript.id):
        retry(session, job.id)
        session.commit()
        return 0, f"transcript {transcript_id}: failed job re-queued"
    enqueue(session, JobKind.tag, recording.id, transcript_id=transcript.id)
    session.commit()
    return 0, f"transcript {transcript_id}: queued"


def tag(
    pending: Annotated[
        bool,
        typer.Option("--pending", help="Queue every done transcript that has no tag job and no pending suggestion."),
    ] = False,
    transcript: Annotated[
        uuid.UUID | None, typer.Option("--transcript", help="Queue or retry tagging of one transcript.")
    ] = None,
    all_: Annotated[
        bool, typer.Option("--all", help="Queue every recording's done transcript for new suggestions.")
    ] = False,
    pending_only: Annotated[
        bool, typer.Option("--pending-only", help="With --all: only recordings that have no category assignment.")
    ] = False,
) -> None:
    """Queue tagging: sweep missed transcripts, retry one, or re-tag them all. The worker does the tagging."""
    if [pending, transcript is not None, all_].count(True) != 1:
        typer.echo("give exactly one of --pending, --transcript ID or --all", err=True)
        raise typer.Exit(code=2)
    if pending_only and not all_:
        typer.echo("--pending-only goes with --all", err=True)
        raise typer.Exit(code=2)
    init_telemetry(SERVICE_CLI, get_settings())
    try:
        try:
            with get_session_factory()() as session:
                if transcript is not None:
                    code, message = _tag_one(session, transcript)
                else:
                    if pending:
                        queued, skipped = _tag_sweep(session)
                        note = f"skipped {skipped} failed transcript(s); retry each with --transcript ID"
                    else:
                        queued, skipped = _tag_all(session, pending_only=pending_only)
                        note = f"{skipped} transcript(s) already queued or running"
                    typer.echo(f"queued {queued} transcript(s) for tagging")
                    if skipped:
                        typer.echo(note)
                    return
        except SQLAlchemyError as exc:
            log.error("db_error: database unreachable: %s", exc)
            typer.echo(f"{ErrorCode.db_error.value}: database unreachable: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(message, err=code != 0)
        raise typer.Exit(code=code)
    finally:
        shutdown_telemetry()
