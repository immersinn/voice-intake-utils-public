# SPDX-License-Identifier: AGPL-3.0-or-later
"""The `v_recording_status` view (design D7): transfer state and pipeline stage derived on two independent axes."""

import uuid

from sqlalchemy import BigInteger, Boolean, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

VIEW_NAME = "v_recording_status"

V_RECORDING_STATUS_SQL = """
CREATE VIEW v_recording_status AS
SELECT
    r.id AS recording_id,
    CASE
        WHEN r.status = 'failed' THEN 'failed'
        WHEN r.status = 'discovered' THEN 'transferring'
        WHEN r.archive_path IS NOT NULL THEN 'archived'
        WHEN r.origin = 'backfill' THEN 'not_on_recorder'
        ELSE 'archive_pending'
    END AS transfer_state,
    CASE
        WHEN r.discarded_at IS NOT NULL THEN 'discarded'
        WHEN lj.status = 'failed' THEN 'failed'
        WHEN act.has_transcribe THEN 'transcribing'
        WHEN act.has_tag THEN 'tagging'
        WHEN ps.id IS NOT NULL THEN 'tagged'
        WHEN r.category_id IS NOT NULL THEN 'reviewed'
        WHEN dt.id IS NOT NULL THEN 'transcribed'
        ELSE 'transferred'
    END AS pipeline_stage,
    CASE
        WHEN lj.status = 'failed' THEN lj.error_code
        ELSE COALESCE(r.error_code, CASE WHEN r.archive_error IS NOT NULL THEN 'archive_error' END)
    END AS error_code,
    CASE
        WHEN lj.status = 'failed' THEN lj.last_error
        ELSE r.archive_error
    END AS error_message,
    lj.id AS latest_job_id,
    lj.kind AS latest_job_kind,
    lj.status AS latest_job_status,
    dt.id AS done_transcript_id,
    ps.id AS pending_suggestion_id,
    (act.has_transcribe OR act.has_tag) AS has_active_job
FROM recordings r
LEFT JOIN LATERAL (
    SELECT j.id, j.kind, j.status, j.error_code, j.last_error
    FROM jobs j WHERE j.recording_id = r.id ORDER BY j.id DESC LIMIT 1
) lj ON true
CROSS JOIN LATERAL (
    SELECT
        COALESCE(bool_or(j.kind = 'transcribe'), false) AS has_transcribe,
        COALESCE(bool_or(j.kind = 'tag'), false) AS has_tag
    FROM jobs j WHERE j.recording_id = r.id AND j.status IN ('queued', 'running')
) act
LEFT JOIN LATERAL (
    SELECT t.id FROM transcripts t WHERE t.recording_id = r.id AND t.status = 'done' LIMIT 1
) dt ON true
LEFT JOIN LATERAL (
    SELECT s.id FROM tag_suggestions s JOIN transcripts t ON t.id = s.transcript_id
    WHERE t.recording_id = r.id AND s.status = 'pending'
    ORDER BY s.created_at DESC, s.id DESC LIMIT 1
) ps ON true
"""

V_RECORDING_STATUS_COLUMNS = (
    "recording_id",
    "transfer_state",
    "pipeline_stage",
    "error_code",
    "error_message",
    "latest_job_id",
    "latest_job_kind",
    "latest_job_status",
    "done_transcript_id",
    "pending_suggestion_id",
    "has_active_job",
)


class _ViewBase(DeclarativeBase):
    """Separate registry: the view must not be created by `Base.metadata` or touched by migrations."""


class RecordingStatus(_ViewBase):
    """Read-only mapping of `v_recording_status`."""

    __tablename__ = VIEW_NAME

    recording_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    transfer_state: Mapped[str] = mapped_column(Text)
    pipeline_stage: Mapped[str] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    latest_job_id: Mapped[int | None] = mapped_column(BigInteger)
    latest_job_kind: Mapped[str | None] = mapped_column(Text)
    latest_job_status: Mapped[str | None] = mapped_column(Text)
    done_transcript_id: Mapped[uuid.UUID | None] = mapped_column()
    pending_suggestion_id: Mapped[uuid.UUID | None] = mapped_column()
    has_active_job: Mapped[bool] = mapped_column(Boolean)


recording_status_table = RecordingStatus.__table__
