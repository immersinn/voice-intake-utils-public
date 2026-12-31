# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recordings: list, detail, audio, retry, undiscard."""

import uuid
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse
from sqlalchemy import String, cast, exists, func, or_, select
from sqlalchemy.orm import Session

from voiceintake.api.deps import SessionDep, SettingsDep
from voiceintake.api.errors import ApiError, ErrorBody, not_found
from voiceintake.api.routers.transfers import item_rows
from voiceintake.api.schemas import (
    JobRow,
    JobSummary,
    RecordingDetail,
    RecordingList,
    RecordingRow,
    RetryRequest,
    ReviewSummary,
    SuggestionSummary,
    TimelineEvent,
    TranscriptSummary,
)
from voiceintake.db import queue
from voiceintake.db.enums import (
    ErrorCode,
    JobKind,
    JobStatus,
    PipelineStage,
    ReviewAction,
    TranscriptStatus,
    TransferState,
)
from voiceintake.db.models import (
    Category,
    CategoryVersion,
    Job,
    Recording,
    Review,
    TagSuggestion,
    Transcript,
    TransferItem,
    TransferRun,
)
from voiceintake.db.views import RecordingStatus
from voiceintake.stt.model_files import configured_identity
from voiceintake.worker.transcribe import has_current_transcript

router = APIRouter(tags=["recordings"])

_AUDIO_TYPES = {".mp3": "audio/mpeg", ".wav": "audio/wav"}


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _build_rows(session: Session, conditions: list[Any], limit: int, offset: int) -> tuple[list[RecordingRow], int]:
    total = session.scalar(
        select(func.count())
        .select_from(Recording)
        .join(RecordingStatus, RecordingStatus.recording_id == Recording.id)
        .where(*conditions)
    )
    stmt = (
        select(Recording, RecordingStatus, Category.name)
        .join(RecordingStatus, RecordingStatus.recording_id == Recording.id)
        .outerjoin(Category, Category.id == Recording.category_id)
        .where(*conditions)
        .order_by(
            Recording.recorded_at.desc().nulls_last(), Recording.pulled_at.desc().nulls_last(), Recording.id.desc()
        )
        .offset(offset)
        .limit(limit)
    )
    found = session.execute(stmt).all()
    job_ids = [st.latest_job_id for _, st, _ in found if st.latest_job_id is not None]
    jobs = {j.id: j for j in session.scalars(select(Job).where(Job.id.in_(job_ids)))} if job_ids else {}
    rows = []
    for rec, st, category_name in found:
        assignment = None
        if rec.category_id is not None and rec.category_version is not None:
            assignment = {
                "category_id": rec.category_id,
                "category_name": category_name,
                "category_version": rec.category_version,
                "assigned_at": rec.assigned_at,
            }
        job = jobs.get(st.latest_job_id) if st.latest_job_id is not None else None
        rows.append(
            RecordingRow.model_validate(
                {
                    **{
                        c.key: getattr(rec, c.key)
                        for c in Recording.__table__.columns
                        if c.key in RecordingRow.model_fields
                    },
                    "transfer_state": st.transfer_state,
                    "pipeline_stage": st.pipeline_stage,
                    "error_code": st.error_code,
                    "error_message": st.error_message,
                    "latest_job": JobSummary.model_validate(job) if job else None,
                    "done_transcript_id": st.done_transcript_id,
                    "pending_suggestion_id": st.pending_suggestion_id,
                    "assignment": assignment,
                }
            )
        )
    return rows, total or 0


def _one(session: Session, recording_id: uuid.UUID) -> RecordingRow:
    rows, _ = _build_rows(session, [Recording.id == recording_id], 1, 0)
    if not rows:
        raise not_found("recording")
    return rows[0]


@router.get("/recordings")
def list_recordings(
    session: SessionDep,
    stage: PipelineStage | None = None,
    transfer_state: TransferState | None = None,
    error_code: str | None = None,
    folder: str | None = None,
    q: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RecordingList:
    conditions: list[Any] = []
    if stage is not None:
        conditions.append(RecordingStatus.pipeline_stage == stage.value)
    if transfer_state is not None:
        conditions.append(RecordingStatus.transfer_state == transfer_state.value)
    if error_code:
        conditions.append(RecordingStatus.error_code == error_code)
    if folder:
        conditions.append(Recording.source_folder == folder)
    if q:
        pattern = f"%{_escape_like(q)}%"
        conditions.append(
            or_(
                Recording.original_name.ilike(pattern, escape="\\"),
                Recording.device_path.ilike(pattern, escape="\\"),
                cast(Recording.id, String).ilike(pattern, escape="\\"),
            )
        )
    items, total = _build_rows(session, conditions, limit, offset)
    return RecordingList(items=items, total=total)


def _timeline(session: Session, rec: RecordingRow, reviews: list[ReviewSummary]) -> list[TimelineEvent]:
    events: list[TimelineEvent] = []
    for event, at in (("pulled", rec.pulled_at), ("verified", rec.verified_at), ("archived", rec.archived_at)):
        if at is not None:
            events.append(TimelineEvent(at=at, event=event, detail=rec.archive_path if event == "archived" else None))
    if rec.archive_error is not None:
        at = rec.verified_at or rec.pulled_at
        events.append(
            TimelineEvent(
                at=at, event="archive_failed", detail=rec.archive_error, error_code=ErrorCode.archive_error.value
            )
        )
    if rec.discarded_at is not None:
        events.append(TimelineEvent(at=rec.discarded_at, event="discarded"))
    # an un-discard clears `discarded_at`, so the discard review (undone) is what remembers both events
    for review in reviews:
        if review.action == ReviewAction.discard.value and review.undone_at is not None:
            events.append(TimelineEvent(at=review.reviewed_at, event="discarded"))
            events.append(TimelineEvent(at=review.undone_at, event="undiscarded"))
    for job in session.scalars(select(Job).where(Job.recording_id == rec.id)):
        events.append(
            TimelineEvent(
                at=job.created_at,
                event=f"job_{job.kind}_{job.status}",
                detail=job.last_error,
                error_code=job.error_code,
            )
        )
    seen = session.execute(
        select(TransferItem, TransferRun.started_at)
        .join(TransferRun, TransferRun.id == TransferItem.run_id)
        .where(TransferItem.recording_id == rec.id)
    ).all()
    for item, started in seen:
        events.append(
            TimelineEvent(
                at=started,
                event="seen_in_run",
                detail=f"run {item.run_id}: copy {item.copy_outcome}, archive {item.archive_outcome}",
                error_code=item.error_code,
            )
        )
    events.sort(key=lambda e: e.at)
    return events


# The name the category had at the stored version (its history row), else its current name: a suggestion or review
# made before a rename keeps the old name beside the old version. The queries outer-join `Category` and
# `CategoryVersion` on (category id, stored version).
_VERSION_NAME = func.coalesce(CategoryVersion.name, Category.name)


def _suggestions(session: Session, recording_id: uuid.UUID) -> list[SuggestionSummary]:
    """The recording's suggestions across its transcripts, newest first."""
    stmt = (
        select(TagSuggestion, _VERSION_NAME)
        .join(Transcript, Transcript.id == TagSuggestion.transcript_id)
        .outerjoin(Category, Category.id == TagSuggestion.best_category_id)
        .outerjoin(
            CategoryVersion,
            (CategoryVersion.category_id == TagSuggestion.best_category_id)
            & (CategoryVersion.version == TagSuggestion.best_category_version),
        )
        .where(Transcript.recording_id == recording_id)
        .order_by(TagSuggestion.created_at.desc(), TagSuggestion.id.desc())
    )
    return [
        SuggestionSummary(
            id=s.id,
            status=s.status,
            created_at=s.created_at,
            transcript_id=s.transcript_id,
            bucket=s.bucket,
            confidence=s.confidence,
            best_category_id=s.best_category_id,
            best_category_name=name,
            best_category_version=s.best_category_version,
            proposed_category=s.proposed_category,
            classifier_version_id=s.classifier_version_id,
            input_sha256=s.input_sha256,
            trace_id=s.trace_id,
        )
        for s, name in session.execute(stmt).all()
    ]


def _reviews(session: Session, recording_id: uuid.UUID) -> list[ReviewSummary]:
    """The recording's reviews (one per decided suggestion), newest first."""
    stmt = (
        select(Review, _VERSION_NAME)
        .join(TagSuggestion, TagSuggestion.id == Review.suggestion_id)
        .join(Transcript, Transcript.id == TagSuggestion.transcript_id)
        .outerjoin(Category, Category.id == Review.final_category_id)
        .outerjoin(
            CategoryVersion,
            (CategoryVersion.category_id == Review.final_category_id)
            & (CategoryVersion.version == Review.final_category_version),
        )
        .where(Transcript.recording_id == recording_id)
        .order_by(Review.reviewed_at.desc(), Review.id.desc())
    )
    return [ReviewSummary.from_review(r, name) for r, name in session.execute(stmt).all()]


def _detail(session: Session, recording_id: uuid.UUID) -> RecordingDetail:
    row = _one(session, recording_id)
    reviews = _reviews(session, recording_id)
    return RecordingDetail(
        **row.model_dump(),
        timeline=_timeline(session, row, reviews),
        transfer_items=item_rows(session, TransferItem.recording_id == recording_id),
        transcripts=[
            TranscriptSummary.model_validate(t)
            for t in session.scalars(
                select(Transcript)
                .where(Transcript.recording_id == recording_id)
                .order_by(Transcript.version.desc(), Transcript.created_at.desc())
            )
        ],
        suggestions=_suggestions(session, recording_id),
        reviews=reviews,
    )


@router.get("/recordings/{recording_id}", responses={404: {"model": ErrorBody}})
def get_recording(recording_id: uuid.UUID, session: SessionDep) -> RecordingDetail:
    return _detail(session, recording_id)


@router.get("/recordings/{recording_id}/audio", response_class=FileResponse, responses={404: {"model": ErrorBody}})
def get_recording_audio(recording_id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> FileResponse:
    rec = session.get(Recording, recording_id)
    if rec is None:
        raise not_found("recording")
    root = Path(settings.RAW_DATA_DIR).resolve()
    path = Path(rec.raw_path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise not_found("audio file")
    return FileResponse(path, media_type=_AUDIO_TYPES.get(path.suffix.lower(), "application/octet-stream"))


@router.post(
    "/recordings/{recording_id}/retry",
    responses={404: {"model": ErrorBody}, 409: {"model": ErrorBody}},
)
def retry_recording(recording_id: uuid.UUID, body: RetryRequest, session: SessionDep, settings: SettingsDep) -> JobRow:
    if session.get(Recording, recording_id) is None:
        raise not_found("recording")
    job = session.scalars(
        select(Job)
        .where(Job.recording_id == recording_id, Job.kind == body.stage.value)
        .order_by(Job.id.desc())
        .limit(1)
        .with_for_update()
    ).first()
    if job is None or job.status != JobStatus.failed.value:
        raise ApiError(409, ErrorCode.stale_status.value, f"no failed {body.stage.value} job to retry")
    # a failed re-transcription is retried while the recording's done transcript is outdated (design D2)
    if body.stage is JobKind.transcribe and session.scalar(
        select(has_current_transcript(recording_id, configured_identity(settings)))
    ):
        raise ApiError(409, ErrorCode.stale_status.value, "already transcribed")
    queue.retry(session, job.id)
    session.commit()
    return JobRow.model_validate(job)


@router.post(
    "/recordings/{recording_id}/undiscard",
    responses={404: {"model": ErrorBody}, 409: {"model": ErrorBody}},
)
def undiscard_recording(recording_id: uuid.UUID, session: SessionDep) -> RecordingDetail:
    """Return a discarded recording to review: clear `discarded_at`, mark its discard reviews undone and queue a re-tag
    of its done transcript (an active `tag` job is reused). One transaction; the old assignment stays cleared."""
    # lock order: the recording, then its reviews (as the review decisions do)
    rec = session.get(Recording, recording_id, with_for_update=True)
    if rec is None:
        raise not_found("recording")
    if rec.discarded_at is None:
        raise ApiError(409, ErrorCode.stale_status.value, "recording is not discarded")
    rec.discarded_at = None
    # every discard review not yet undone: a second pending suggestion can be discarded while the recording is
    discards = session.scalars(
        select(Review)
        .join(TagSuggestion, TagSuggestion.id == Review.suggestion_id)
        .join(Transcript, Transcript.id == TagSuggestion.transcript_id)
        .where(
            Transcript.recording_id == recording_id,
            Review.action == ReviewAction.discard.value,
            Review.undone_at.is_(None),
        )
        .with_for_update(of=Review)
    ).all()
    for discard in discards:
        discard.undone_at = func.now()
    # without a done transcript there is nothing to tag; the recording just leaves `discarded`. A running
    # transcription queues its own tag job when it finishes, so tagging the transcript it replaces is skipped.
    transcribing = session.scalar(
        select(
            exists().where(
                Job.recording_id == recording_id,
                Job.kind == JobKind.transcribe.value,
                Job.status.in_([JobStatus.queued.value, JobStatus.running.value]),
            )
        )
    )
    transcript_id = session.scalars(
        select(Transcript.id)
        .where(Transcript.recording_id == recording_id, Transcript.status == TranscriptStatus.done.value)
        .order_by(Transcript.version.desc(), Transcript.created_at.desc())
        .limit(1)
    ).first()
    if transcript_id is not None and not transcribing:
        queue.enqueue(session, JobKind.tag, recording_id, transcript_id=transcript_id)
    session.commit()
    return _detail(session, recording_id)
