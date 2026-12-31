# SPDX-License-Identifier: AGPL-3.0-or-later
"""Counts shared by `GET /api/stats` and `vi status` (design D14, task 5.2)."""

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from voiceintake.db.enums import Bucket, JobStatus, PipelineStage, SuggestionStatus, TransferState
from voiceintake.db.models import Job, Recording, TagSuggestion
from voiceintake.db.views import RecordingStatus


class Stats(BaseModel):
    pipeline_stages: dict[str, int]
    transfer_states: dict[str, int]
    error_codes: dict[str, int]
    buckets: dict[str, int]
    active_jobs: int


class FailedRecording(BaseModel):
    id: str
    original_name: str
    error_code: str | None
    error_message: str | None


def _counts(session: Session, column: InstrumentedAttribute[str]) -> dict[str, int]:
    rows = session.execute(select(column, func.count()).group_by(column)).all()
    return {str(key): count for key, count in rows}


def compute_stats(session: Session) -> Stats:
    stages = {s.value: 0 for s in PipelineStage}
    stages.update(_counts(session, RecordingStatus.pipeline_stage))
    states = {s.value: 0 for s in TransferState}
    states.update(_counts(session, RecordingStatus.transfer_state))
    codes = {
        str(code): n
        for code, n in session.execute(
            select(RecordingStatus.error_code, func.count())
            .where(RecordingStatus.error_code.is_not(None))
            .group_by(RecordingStatus.error_code)
            .order_by(RecordingStatus.error_code)
        ).all()
    }
    buckets = {b.value: 0 for b in Bucket}
    buckets.update(
        {
            str(b): n
            for b, n in session.execute(
                select(TagSuggestion.bucket, func.count())
                .where(TagSuggestion.status == SuggestionStatus.pending.value)
                .group_by(TagSuggestion.bucket)
            ).all()
        }
    )
    active = session.scalar(
        select(func.count()).select_from(Job).where(Job.status.in_([JobStatus.queued.value, JobStatus.running.value]))
    )
    return Stats(
        pipeline_stages=stages, transfer_states=states, error_codes=codes, buckets=buckets, active_jobs=active or 0
    )


def failed_recordings(session: Session) -> list[FailedRecording]:
    """Recordings whose pipeline stage or transfer state is `failed`, oldest first."""
    rows = session.execute(
        select(Recording.id, Recording.original_name, RecordingStatus.error_code, RecordingStatus.error_message)
        .join(RecordingStatus, RecordingStatus.recording_id == Recording.id)
        .where(
            (RecordingStatus.pipeline_stage == PipelineStage.failed.value)
            | (RecordingStatus.transfer_state == TransferState.failed.value)
        )
        .order_by(Recording.recorded_at.asc().nulls_last(), Recording.pulled_at.asc(), Recording.id)
    ).all()
    return [FailedRecording(id=str(i), original_name=n, error_code=c, error_message=m) for i, n, c, m in rows]
