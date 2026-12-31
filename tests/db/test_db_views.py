# SPDX-License-Identifier: AGPL-3.0-or-later
from datetime import UTC, datetime

from db_helpers import assign, make_job, make_recording, make_suggestion, make_transcript, seed_category
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from voiceintake.db.enums import (
    ErrorCode,
    JobKind,
    JobStatus,
    PipelineStage,
    RecordingOrigin,
    RecordingStatus,
    SuggestionStatus,
    TranscriptStatus,
    TransferState,
)
from voiceintake.db.views import V_RECORDING_STATUS_COLUMNS
from voiceintake.db.views import RecordingStatus as RecordingStatusView


def status(session: Session, rec) -> RecordingStatusView:  # noqa: ANN001
    session.flush()
    session.expire_all()
    return session.get_one(RecordingStatusView, rec.id)


def test_view_columns(session: Session) -> None:
    cols = [c["name"] for c in inspect(session.connection()).get_columns("v_recording_status")]
    assert tuple(cols) == V_RECORDING_STATUS_COLUMNS


def test_plain_verified_device_recording(session: Session) -> None:
    v = status(session, make_recording(session))
    assert v.transfer_state == TransferState.archive_pending
    assert v.pipeline_stage == PipelineStage.transferred
    assert v.error_code is None
    assert v.has_active_job is False
    assert v.latest_job_id is None


def test_archived_with_pending_suggestion_is_tagged(session: Session) -> None:
    rec = make_recording(session, status=RecordingStatus.archived.value, archive_path="ARCHIVE/x.mp3")
    t = make_transcript(session, rec, TranscriptStatus.done)
    s = make_suggestion(session, t, SuggestionStatus.pending)
    make_job(session, rec, JobKind.tag, JobStatus.done)
    v = status(session, rec)
    assert (v.transfer_state, v.pipeline_stage) == (TransferState.archived, PipelineStage.tagged)
    assert v.pending_suggestion_id == s.id
    assert v.done_transcript_id == t.id


def test_archive_lags_transcription(session: Session) -> None:
    rec = make_recording(session, archive_error="move failed")
    t = make_transcript(session, rec, TranscriptStatus.done)
    s = make_suggestion(session, t, SuggestionStatus.reviewed)
    assign(session, rec, s, seed_category(session))
    v = status(session, rec)
    assert (v.transfer_state, v.pipeline_stage) == (TransferState.archive_pending, PipelineStage.reviewed)
    assert v.error_code == ErrorCode.archive_error
    assert v.error_message == "move failed"


def test_re_review_pending_is_tagged(session: Session) -> None:
    rec = make_recording(session)
    t = make_transcript(session, rec, TranscriptStatus.done)
    old = make_suggestion(session, t, SuggestionStatus.reviewed)
    assign(session, rec, old, seed_category(session))
    make_suggestion(session, t, SuggestionStatus.pending)
    assert status(session, rec).pipeline_stage == PipelineStage.tagged


def test_backfill_is_not_on_recorder(session: Session) -> None:
    rec = make_recording(session, origin=RecordingOrigin.backfill.value, device_path=None, source_folder=None)
    assert status(session, rec).transfer_state == TransferState.not_on_recorder


def test_discarded_wins_over_failed_job(session: Session) -> None:
    rec = make_recording(session, discarded_at=datetime.now(UTC))
    make_job(session, rec, JobKind.tag, JobStatus.failed)
    assert status(session, rec).pipeline_stage == PipelineStage.discarded


def test_failed_job_reports_its_error(session: Session) -> None:
    rec = make_recording(session)
    make_job(session, rec, JobKind.transcribe, JobStatus.failed, error_code="decode_error", last_error="bad audio")
    v = status(session, rec)
    assert v.pipeline_stage == PipelineStage.failed
    assert (v.error_code, v.error_message) == ("decode_error", "bad audio")
    assert (v.latest_job_kind, v.latest_job_status) == ("transcribe", "failed")
    assert v.has_active_job is False


def test_older_failed_job_does_not_fail_stage(session: Session) -> None:
    rec = make_recording(session)
    make_job(session, rec, JobKind.transcribe, JobStatus.failed, error_code="decode_error")
    make_job(session, rec, JobKind.transcribe, JobStatus.done)
    v = status(session, rec)
    assert v.pipeline_stage == PipelineStage.transferred
    assert v.error_code is None


def test_queued_transcribe_job_is_transcribing(session: Session) -> None:
    rec = make_recording(session)
    make_job(session, rec, JobKind.transcribe, JobStatus.queued)
    v = status(session, rec)
    assert v.pipeline_stage == PipelineStage.transcribing
    assert v.has_active_job is True


def test_running_tag_job_is_tagging(session: Session) -> None:
    rec = make_recording(session)
    make_transcript(session, rec, TranscriptStatus.done)
    make_job(session, rec, JobKind.tag, JobStatus.running)
    assert status(session, rec).pipeline_stage == PipelineStage.tagging


def test_done_transcript_only_is_transcribed(session: Session) -> None:
    rec = make_recording(session)
    make_transcript(session, rec, TranscriptStatus.done)
    assert status(session, rec).pipeline_stage == PipelineStage.transcribed


def test_recording_failed_transfer_state(session: Session) -> None:
    rec = make_recording(session, status=RecordingStatus.failed.value, error_code="verify_mismatch")
    v = status(session, rec)
    assert v.transfer_state == TransferState.failed
    assert v.error_code == ErrorCode.verify_mismatch


def test_discovered_is_transferring(session: Session) -> None:
    rec = make_recording(session, status=RecordingStatus.discovered.value)
    assert status(session, rec).transfer_state == TransferState.transferring


def test_view_is_read_only_mapping_of_every_recording(session: Session) -> None:
    make_recording(session)
    make_recording(session)
    assert session.execute(text("SELECT count(*) FROM v_recording_status")).scalar() == 2
