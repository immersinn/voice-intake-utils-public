# SPDX-License-Identifier: AGPL-3.0-or-later
import uuid
from datetime import UTC, datetime

import pytest
from db_helpers import assign, make_job, make_recording, make_suggestion, make_transcript, seed_category
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from voiceintake.cli import app
from voiceintake.config import Settings
from voiceintake.db.enums import JobKind, JobStatus, RecordingStatus, SuggestionStatus, TranscriptStatus
from voiceintake.db.models import Job, Recording, Transcript
from voiceintake.stt.model_files import pinned_info

PINNED = pinned_info()
CURRENT = {"model_name": PINNED.model_name, "model_version": PINNED.model_version}
OLD = {"model_name": "fluid/int8", "model_version": "rev:old"}

runner = CliRunner()


def _jobs(session: Session) -> list[Job]:
    session.rollback()
    return list(session.scalars(select(Job).where(Job.kind == "transcribe").order_by(Job.id)))


def test_pending_sweep(session: Session, settings: Settings) -> None:
    eligible = make_recording(session)
    archived = make_recording(session, status=RecordingStatus.archived.value)
    make_recording(session, status=RecordingStatus.discovered.value)
    done = make_recording(session)
    make_transcript(session, done, TranscriptStatus.done)
    queued = make_recording(session)
    make_job(session, queued, JobKind.transcribe, JobStatus.queued)
    running = make_recording(session)
    make_job(session, running, JobKind.transcribe, JobStatus.running)
    failed = make_recording(session)
    make_job(session, failed, JobKind.transcribe, JobStatus.failed, error_code="decode_error")
    session.commit()
    result = runner.invoke(app, ["transcribe", "--pending"])
    assert result.exit_code == 0, result.output
    assert "queued 2 recording" in result.output
    assert "skipped 1 failed recording" in result.output
    jobs = _jobs(session)
    assert {j.recording_id for j in jobs} == {eligible.id, archived.id, queued.id, running.id, failed.id}
    assert [j.status for j in jobs if j.recording_id == failed.id] == ["failed"]
    assert runner.invoke(app, ["transcribe", "--pending"]).output.startswith("queued 0")


def test_mutual_exclusion(settings: Settings) -> None:
    assert runner.invoke(app, ["transcribe"]).exit_code == 2
    both = runner.invoke(app, ["transcribe", "--pending", "--recording", str(uuid.uuid4())])
    assert both.exit_code == 2


def _outdated(session: Session, **recording: object) -> Recording:
    rec = make_recording(session, **recording)
    make_transcript(session, rec, TranscriptStatus.done, **OLD)
    return rec


def test_outdated_sweep(session: Session, settings: Settings) -> None:
    stale = [_outdated(session), _outdated(session), _outdated(session, status=RecordingStatus.archived.value)]
    discarded = _outdated(session, discarded_at=datetime.now(UTC))
    already = _outdated(session)
    make_job(session, already, JobKind.transcribe, JobStatus.running)
    failed = _outdated(session)  # a failed job does not block a new one
    make_job(session, failed, JobKind.transcribe, JobStatus.failed)
    current = make_recording(session)
    make_transcript(session, current, TranscriptStatus.done, **CURRENT)
    untranscribed = make_recording(session)
    session.commit()
    result = runner.invoke(app, ["transcribe", "--outdated"])
    assert result.exit_code == 0, result.output
    assert "queued 4 recording(s)" in result.output
    assert "skipped 1 discarded recording(s)" in result.output
    assert "skipped 1 recording(s) already queued or running" in result.output
    queued = {j.recording_id for j in _jobs(session) if j.status == "queued"}
    assert queued == {*(r.id for r in stale), failed.id}
    assert not queued & {discarded.id, current.id, untranscribed.id}
    again = runner.invoke(app, ["transcribe", "--outdated"])
    assert again.exit_code == 0 and again.output.startswith("queued 0 recording(s)")
    assert "skipped 1 discarded" in again.output and "skipped 5 recording(s) already queued" in again.output


def test_outdated_sweep_with_nothing_outdated(session: Session, settings: Settings) -> None:
    make_transcript(session, make_recording(session), TranscriptStatus.done, **CURRENT)
    session.commit()
    result = runner.invoke(app, ["transcribe", "--outdated"])
    assert result.exit_code == 0 and result.output.strip() == "queued 0 recording(s) for transcription"
    assert _jobs(session) == []


def test_pending_sweep_ignores_outdated_transcripts(session: Session, settings: Settings) -> None:
    rec = _outdated(session)
    session.commit()
    result = runner.invoke(app, ["transcribe", "--pending"])
    assert result.exit_code == 0 and result.output.startswith("queued 0")
    assert _jobs(session) == [] and rec.id


def test_recording_with_outdated_transcript_is_queued(session: Session, settings: Settings) -> None:
    rec = _outdated(session)
    session.commit()
    result = runner.invoke(app, ["transcribe", "--recording", str(rec.id)])
    assert result.exit_code == 0, result.output
    assert [j.recording_id for j in _jobs(session)] == [rec.id]


def test_recording_discarded_with_outdated_transcript_is_refused(session: Session, settings: Settings) -> None:
    rec = _outdated(session, discarded_at=datetime.now(UTC))
    session.commit()
    result = runner.invoke(app, ["transcribe", "--recording", str(rec.id)])
    assert result.exit_code == 2 and "discarded" in result.output
    assert _jobs(session) == []


@pytest.mark.parametrize(
    "args",
    [
        ["--outdated", "--pending"],
        ["--outdated", "--recording", str(uuid.uuid4())],
        ["--pending", "--recording", str(uuid.uuid4()), "--outdated"],
    ],
)
def test_outdated_conflicting_flags_queue_nothing(session: Session, settings: Settings, args: list[str]) -> None:
    _outdated(session)
    session.commit()
    result = runner.invoke(app, ["transcribe", *args])
    assert result.exit_code == 2
    assert _jobs(session) == []


def test_outdated_database_unreachable(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x:y@127.0.0.1:1/none?connect_timeout=1")
    from voiceintake.config import get_settings
    from voiceintake.db import session as db_session

    get_settings.cache_clear()
    db_session._engine_for.cache_clear()
    try:
        result = runner.invoke(app, ["transcribe", "--outdated"])
    finally:
        get_settings.cache_clear()
        db_session._engine_for.cache_clear()
    assert result.exit_code == 1 and "db_error" in result.output


def test_unknown_and_invalid_id(session: Session, settings: Settings) -> None:
    assert runner.invoke(app, ["transcribe", "--recording", str(uuid.uuid4())]).exit_code == 1
    assert runner.invoke(app, ["transcribe", "--recording", "nope"]).exit_code == 2


def test_recording_already_transcribed(session: Session, settings: Settings) -> None:
    rec = make_recording(session)
    make_transcript(session, rec, TranscriptStatus.done, **CURRENT)
    session.commit()
    result = runner.invoke(app, ["transcribe", "--recording", str(rec.id)])
    assert result.exit_code == 2
    assert "already transcribed with the configured model" in result.output
    assert _jobs(session) == []


def test_recording_not_eligible(session: Session, settings: Settings) -> None:
    rec = make_recording(session, status=RecordingStatus.discovered.value)
    session.commit()
    result = runner.invoke(app, ["transcribe", "--recording", str(rec.id)])
    assert result.exit_code == 2
    assert "discovered" in result.output
    assert _jobs(session) == []


def test_recording_queues_new_job_then_reports_queued(session: Session, settings: Settings) -> None:
    rec = make_recording(session)
    session.commit()
    first = runner.invoke(app, ["transcribe", "--recording", str(rec.id)])
    assert first.exit_code == 0 and len(_jobs(session)) == 1
    second = runner.invoke(app, ["transcribe", "--recording", str(rec.id)])
    assert second.exit_code == 0 and "already queued" in second.output
    assert len(_jobs(session)) == 1


def test_recording_retries_failed_job(session: Session, settings: Settings) -> None:
    rec = make_recording(session)
    make_job(
        session,
        rec,
        JobKind.transcribe,
        JobStatus.failed,
        attempts=3,
        error_code="decode_error",
        last_error="bad audio",
        run_after=datetime(2020, 1, 1, tzinfo=UTC),
    )
    session.commit()
    result = runner.invoke(app, ["transcribe", "--recording", str(rec.id)])
    assert result.exit_code == 0, result.output
    (job,) = _jobs(session)
    assert (job.status, job.attempts, job.last_error, job.error_code) == ("queued", 0, "bad audio", None)


def test_database_unreachable(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x:y@127.0.0.1:1/none?connect_timeout=1")
    from voiceintake.config import get_settings

    get_settings.cache_clear()
    from voiceintake.db import session as db_session

    db_session._engine_for.cache_clear()
    try:
        result = runner.invoke(app, ["transcribe", "--pending"])
    finally:
        get_settings.cache_clear()
        db_session._engine_for.cache_clear()
    assert result.exit_code == 1
    assert "db_error" in result.output


# --------------------------------------------------------------------------- vi tag


def _tags(session: Session) -> list[Job]:
    session.rollback()
    return list(session.scalars(select(Job).where(Job.kind == "tag").order_by(Job.id)))


def _done(session: Session, **recording: object) -> tuple[Recording, Transcript]:
    rec = make_recording(session, **recording)
    return rec, make_transcript(session, rec, TranscriptStatus.done)


def _assigned(session: Session) -> tuple[Recording, Transcript]:
    """A reviewed recording: its category assignment is set."""
    rec, transcript = _done(session)
    journal = seed_category(session, "Journal")
    assign(session, rec, make_suggestion(session, transcript, SuggestionStatus.reviewed, category=journal), journal)
    return rec, transcript


def test_tag_pending_sweep(session: Session, settings: Settings) -> None:
    fresh, fresh_transcript = _done(session)
    queued, _ = _done(session)
    make_job(session, queued, JobKind.tag, JobStatus.queued)
    running, _ = _done(session)
    make_job(session, running, JobKind.tag, JobStatus.running)
    failed, _ = _done(session)
    make_job(session, failed, JobKind.tag, JobStatus.failed, error_code="auth_error")
    kept, kept_transcript = _done(session)  # its re-tag failed, but the old suggestion is still pending
    make_job(session, kept, JobKind.tag, JobStatus.failed, error_code="llm_unavailable")
    make_suggestion(session, kept_transcript, SuggestionStatus.pending)
    retried, _ = _done(session)  # an earlier job failed, the latest one is done
    make_job(session, retried, JobKind.tag, JobStatus.failed)
    make_job(session, retried, JobKind.tag, JobStatus.done)
    orphan, orphan_transcript = _done(session)  # a pending suggestion but no job: nothing to sweep
    make_suggestion(session, orphan_transcript, SuggestionStatus.pending)
    _done(session, discarded_at=datetime.now(UTC))
    for status in (TranscriptStatus.running, TranscriptStatus.failed, TranscriptStatus.superseded):
        make_transcript(session, make_recording(session), status)
    session.commit()
    result = runner.invoke(app, ["tag", "--pending"])
    assert result.exit_code == 0, result.output
    assert "queued 1 transcript(s) for tagging" in result.output
    assert "skipped 1 failed transcript(s); retry each with --transcript ID" in result.output
    jobs = _tags(session)
    assert {j.recording_id for j in jobs} == {fresh.id, queued.id, running.id, failed.id, kept.id, retried.id}
    (new,) = [j for j in jobs if j.recording_id == fresh.id]
    assert (new.status, new.transcript_id, new.attempts) == ("queued", fresh_transcript.id, 0)
    assert [j.status for j in jobs if j.recording_id == failed.id] == ["failed"]
    assert [j.status for j in jobs if j.recording_id == orphan.id] == [] and kept_transcript.id != orphan_transcript.id
    assert runner.invoke(app, ["tag", "--pending"]).output.startswith("queued 0")


def test_tag_pending_sweep_looks_at_the_transcript_not_the_recording(session: Session, settings: Settings) -> None:
    """A new `done` transcript is swept although its recording once had a tag job for an older transcript."""

    def after_job(status: JobStatus) -> tuple[Recording, Transcript, Transcript]:
        rec = make_recording(session)
        old = make_transcript(session, rec, TranscriptStatus.superseded)
        make_job(session, rec, JobKind.tag, status, transcript_id=old.id)
        return rec, old, make_transcript(session, rec, TranscriptStatus.done)

    after_done, _, new_after_done = after_job(JobStatus.done)
    after_failed, _, new_after_failed = after_job(JobStatus.failed)
    after_active, _, _ = after_job(JobStatus.running)  # a second job could not be queued: left for the next sweep
    own_failed, _, own_new = after_job(JobStatus.done)  # the new transcript's own latest job failed
    make_job(session, own_failed, JobKind.tag, JobStatus.failed, transcript_id=own_new.id)
    own_done, _, own_done_transcript = after_job(JobStatus.failed)  # failed before, then done for the new one
    make_job(session, own_done, JobKind.tag, JobStatus.failed, transcript_id=own_done_transcript.id)
    make_job(session, own_done, JobKind.tag, JobStatus.done, transcript_id=own_done_transcript.id)
    session.commit()
    result = runner.invoke(app, ["tag", "--pending"])
    assert result.exit_code == 0, result.output
    assert "queued 2 transcript(s) for tagging" in result.output
    assert "skipped 1 failed transcript(s); retry each with --transcript ID" in result.output  # own_failed only
    queued = [j for j in _tags(session) if j.status == "queued"]
    assert {(j.recording_id, j.transcript_id) for j in queued} == {
        (after_done.id, new_after_done.id),
        (after_failed.id, new_after_failed.id),
    }
    assert [j.status for j in _tags(session) if j.recording_id == after_active.id] == ["running"]
    assert [j.status for j in _tags(session) if j.recording_id == own_failed.id] == ["done", "failed"]
    again = runner.invoke(app, ["tag", "--pending"])
    assert again.output.startswith("queued 0") and "skipped 1 failed" in again.output


def test_tag_option_validation(settings: Settings) -> None:
    some = str(uuid.uuid4())
    for args in (
        [],
        ["--pending", "--all"],
        ["--pending", "--transcript", some],
        ["--all", "--transcript", some],
        ["--pending-only"],
        ["--pending", "--pending-only"],
        ["--transcript", some, "--pending-only"],
    ):
        result = runner.invoke(app, ["tag", *args])
        assert result.exit_code == 2, args
        assert "exactly one" in result.output or "--pending-only goes with --all" in result.output, args
    assert runner.invoke(app, ["tag", "--transcript", "nope"]).exit_code == 2


def test_tag_transcript_queues_then_reports_queued(session: Session, settings: Settings) -> None:
    rec, transcript = _done(session)
    session.commit()
    first = runner.invoke(app, ["tag", "--transcript", str(transcript.id)])
    assert first.exit_code == 0, first.output
    (job,) = _tags(session)
    assert (job.recording_id, job.transcript_id, job.status) == (rec.id, transcript.id, "queued")
    second = runner.invoke(app, ["tag", "--transcript", str(transcript.id)])
    assert second.exit_code == 0 and "already queued" in second.output
    assert len(_tags(session)) == 1


def test_tag_transcript_unknown_not_done_or_discarded(session: Session, settings: Settings) -> None:
    unknown = runner.invoke(app, ["tag", "--transcript", str(uuid.uuid4())])
    assert unknown.exit_code == 1 and "not found" in unknown.output
    superseded = make_transcript(session, make_recording(session), TranscriptStatus.superseded)
    _, discarded = _done(session, discarded_at=datetime.now(UTC))
    session.commit()
    not_done = runner.invoke(app, ["tag", "--transcript", str(superseded.id)])
    assert not_done.exit_code == 2 and "superseded" in not_done.output
    gone = runner.invoke(app, ["tag", "--transcript", str(discarded.id)])
    assert gone.exit_code == 2 and "discarded" in gone.output
    assert _tags(session) == []


def test_tag_transcript_retries_a_failed_job(session: Session, settings: Settings) -> None:
    rec, transcript = _done(session)
    make_job(
        session,
        rec,
        JobKind.tag,
        JobStatus.failed,
        transcript_id=transcript.id,
        attempts=3,
        error_code="auth_error",
        last_error="no key",
        run_after=datetime(2020, 1, 1, tzinfo=UTC),
    )
    session.commit()
    result = runner.invoke(app, ["tag", "--transcript", str(transcript.id)])
    assert result.exit_code == 0 and "failed job re-queued" in result.output
    (job,) = _tags(session)
    assert (job.status, job.attempts, job.last_error, job.error_code) == ("queued", 0, "no key", None)


def test_tag_transcript_queues_a_new_job_after_a_done_job_or_a_failed_one_of_another_transcript(
    session: Session, settings: Settings
) -> None:
    done_rec, done_transcript = _done(session)
    make_job(session, done_rec, JobKind.tag, JobStatus.done, transcript_id=done_transcript.id)
    other_rec, other_transcript = _done(session)
    stale_transcript = make_transcript(session, other_rec, TranscriptStatus.superseded)
    make_job(session, other_rec, JobKind.tag, JobStatus.failed, transcript_id=stale_transcript.id)
    session.commit()
    for transcript in (done_transcript, other_transcript):
        result = runner.invoke(app, ["tag", "--transcript", str(transcript.id)])
        assert result.exit_code == 0 and result.output.strip().endswith("queued"), result.output
    jobs = _tags(session)
    assert [(j.recording_id, j.transcript_id, j.status) for j in jobs[2:]] == [
        (done_rec.id, done_transcript.id, "queued"),
        (other_rec.id, other_transcript.id, "queued"),
    ]
    assert [j.status for j in jobs[:2]] == ["done", "failed"]  # history untouched


def test_tag_all_queues_every_done_transcript_and_changes_no_assignment(session: Session, settings: Settings) -> None:
    plain, plain_transcript = _done(session)
    reviewed, reviewed_transcript = _assigned(session)
    failed, _ = _done(session)
    make_job(session, failed, JobKind.tag, JobStatus.failed)
    tagged, _ = _done(session)
    make_job(session, tagged, JobKind.tag, JobStatus.done)
    queued, _ = _done(session)
    make_job(session, queued, JobKind.tag, JobStatus.queued)
    running, _ = _done(session)
    make_job(session, running, JobKind.tag, JobStatus.running)
    _done(session, discarded_at=datetime.now(UTC))
    make_transcript(session, make_recording(session), TranscriptStatus.failed)
    session.commit()
    before = {j.id for j in _tags(session)}
    result = runner.invoke(app, ["tag", "--all"])
    assert result.exit_code == 0, result.output
    assert "queued 4 transcript(s) for tagging" in result.output
    assert "2 transcript(s) already queued or running" in result.output
    new = {j.recording_id: j for j in _tags(session) if j.id not in before}
    assert set(new) == {plain.id, reviewed.id, failed.id, tagged.id}  # a failed or done job does not stop a new one
    assert {j.status for j in new.values()} == {"queued"}
    assert (new[plain.id].transcript_id, new[reviewed.id].transcript_id) == (
        plain_transcript.id,
        reviewed_transcript.id,
    )
    after = session.get_one(Recording, reviewed.id)
    assert after.category_id is not None and after.assigned_review_id is not None  # still assigned
    assert runner.invoke(app, ["tag", "--all"]).output.startswith("queued 0")  # now every one has an active job


def test_tag_all_pending_only_leaves_assigned_recordings_out(session: Session, settings: Settings) -> None:
    plain, _ = _done(session)
    reviewed, _ = _assigned(session)
    queued, _ = _done(session)
    make_job(session, queued, JobKind.tag, JobStatus.queued)
    _done(session, discarded_at=datetime.now(UTC))
    session.commit()
    result = runner.invoke(app, ["tag", "--all", "--pending-only"])
    assert result.exit_code == 0, result.output
    assert "queued 1 transcript(s) for tagging" in result.output
    assert "1 transcript(s) already queued or running" in result.output
    assert {j.recording_id for j in _tags(session)} == {plain.id, queued.id}
    assert reviewed.id not in {j.recording_id for j in _tags(session)}


def test_tag_database_unreachable(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x:y@127.0.0.1:1/none?connect_timeout=1")
    from voiceintake.config import get_settings

    get_settings.cache_clear()
    from voiceintake.db import session as db_session

    db_session._engine_for.cache_clear()
    try:
        results = [runner.invoke(app, ["tag", *args]) for args in (["--pending"], ["--all"])]
        results.append(runner.invoke(app, ["tag", "--transcript", str(uuid.uuid4())]))
    finally:
        get_settings.cache_clear()
        db_session._engine_for.cache_clear()
    for result in results:
        assert result.exit_code == 1
        assert "db_error" in result.output
