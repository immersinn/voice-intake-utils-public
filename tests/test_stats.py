# SPDX-License-Identifier: AGPL-3.0-or-later
"""`compute_stats` and `failed_recordings` (design D14)."""

from datetime import UTC, datetime, timedelta

from db_helpers import assign, make_job, make_recording, make_suggestion, make_transcript, seed_category
from sqlalchemy.orm import Session

from voiceintake.db.enums import JobKind, JobStatus, PipelineStage, SuggestionStatus, TranscriptStatus, TransferState
from voiceintake.stats import compute_stats, failed_recordings


def test_empty_database_has_every_key_at_zero(session: Session) -> None:
    stats = compute_stats(session)
    assert stats.pipeline_stages == {s.value: 0 for s in PipelineStage}
    assert stats.transfer_states == {s.value: 0 for s in TransferState}
    assert stats.error_codes == {}
    assert stats.buckets == {"high": 0, "low": 0, "new": 0}
    assert stats.active_jobs == 0
    assert failed_recordings(session) == []


def test_counts_reflect_rows(session: Session) -> None:
    a = make_recording(session, archive_path="ARCHIVE/a.mp3")
    b = make_recording(session)
    c = make_recording(session, archive_path="ARCHIVE/c.mp3")
    make_job(session, b, JobKind.transcribe, JobStatus.failed, error_code="decode_error", last_error="boom")
    make_job(session, a, JobKind.tag, JobStatus.running)
    t = make_transcript(session, c, TranscriptStatus.done)
    s = make_suggestion(session, t, SuggestionStatus.pending)
    make_recording(session, archive_error="no space", archive_path=None)
    session.commit()
    stats = compute_stats(session)
    assert stats.pipeline_stages["tagging"] == 1
    assert stats.pipeline_stages["failed"] == 1
    assert stats.pipeline_stages["tagged"] == 1
    assert stats.pipeline_stages["transferred"] == 1
    assert stats.transfer_states["archived"] == 2
    assert stats.transfer_states["archive_pending"] == 2
    assert stats.error_codes == {"archive_error": 1, "decode_error": 1}
    assert stats.buckets["high"] == 1
    assert stats.active_jobs == 1
    assert s.status == "pending"
    failed = failed_recordings(session)
    assert [(f.id, f.error_code, f.error_message) for f in failed] == [(str(b.id), "decode_error", "boom")]


def test_failed_recordings_order_and_reviewed(session: Session) -> None:
    now = datetime.now(UTC)
    old = make_recording(session, recorded_at=now - timedelta(days=2), status="failed", error_code="io_error")
    new = make_recording(session, recorded_at=now - timedelta(days=1))
    make_job(session, new, JobKind.tag, JobStatus.failed, error_code="auth_error")
    r = make_recording(session)
    t = make_transcript(session, r, TranscriptStatus.done)
    assign(session, r, make_suggestion(session, t, SuggestionStatus.reviewed), seed_category(session))
    session.commit()
    failed = failed_recordings(session)
    assert [f.id for f in failed] == [str(old.id), str(new.id)]
    assert failed[0].error_code == "io_error"
