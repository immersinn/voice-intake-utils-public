# SPDX-License-Identifier: AGPL-3.0-or-later
import time
from datetime import UTC, datetime, timedelta

import pytest
from db_helpers import make_job, make_recording, make_transcript
from opentelemetry.sdk.trace import TracerProvider
from sqlalchemy import Engine, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from voiceintake.db import queue
from voiceintake.db.enums import ErrorCode, JobKind, JobStatus, TranscriptStatus
from voiceintake.db.models import Job, Recording, Transcript


def _expire(session: Session, job_id: int) -> None:
    session.execute(update(Job).where(Job.id == job_id).values(lease_until=datetime.now(UTC) - timedelta(seconds=5)))
    session.commit()


def _reload(session: Session, job_id: int) -> Job:
    session.expire_all()
    return session.get_one(Job, job_id)


def test_enqueue_creates_queued_job(session: Session, settings) -> None:  # noqa: ANN001
    rec = make_recording(session)
    job = queue.enqueue(session, JobKind.transcribe, rec.id)
    assert job.id is not None
    assert (job.status, job.attempts, job.max_attempts) == ("queued", 0, settings.JOB_MAX_ATTEMPTS)


def test_enqueue_dedups_queued_and_running(session: Session) -> None:
    rec = make_recording(session)
    first = queue.enqueue(session, JobKind.transcribe, rec.id)
    assert queue.enqueue(session, JobKind.transcribe, rec.id).id == first.id
    first.status = JobStatus.running.value
    assert queue.enqueue(session, JobKind.transcribe, rec.id).id == first.id
    assert queue.enqueue(session, JobKind.tag, rec.id).id != first.id
    first.status = JobStatus.done.value
    assert queue.enqueue(session, JobKind.transcribe, rec.id).id != first.id


def test_enqueue_run_after_and_transcript(session: Session) -> None:
    rec = make_recording(session)
    t = make_transcript(session, rec, TranscriptStatus.done)
    later = datetime.now(UTC) + timedelta(hours=1)
    job = queue.enqueue(session, JobKind.tag, rec.id, transcript_id=t.id, run_after=later)
    assert job.transcript_id == t.id
    assert job.run_after == later
    session.commit()
    assert queue.claim(session, JobKind.tag, lease_s=60) is None


def test_claim_order_and_state(session: Session) -> None:
    r1, r2 = make_recording(session), make_recording(session)
    j1 = queue.enqueue(session, JobKind.transcribe, r1.id)
    j2 = queue.enqueue(session, JobKind.transcribe, r2.id)
    session.commit()
    got = queue.claim(session, JobKind.transcribe, lease_s=60)
    assert got is not None and got.id == j1.id
    assert (got.status, got.attempts) == ("running", 1)
    assert got.lease_until is not None and got.lease_until > datetime.now(UTC)
    nxt = queue.claim(session, JobKind.transcribe, lease_s=60)
    assert nxt is not None and nxt.id == j2.id
    assert queue.claim(session, JobKind.transcribe, lease_s=60) is None
    assert queue.claim(session, JobKind.tag, lease_s=60) is None


def test_claim_records_trace_id(session: Session) -> None:
    rec = make_recording(session)
    queue.enqueue(session, JobKind.transcribe, rec.id)
    session.commit()
    tracer = TracerProvider().get_tracer("test")
    with tracer.start_as_current_span("claim") as span:
        job = queue.claim(session, JobKind.transcribe, lease_s=60)
        expected = format(span.get_span_context().trace_id, "032x")
    assert job is not None
    assert job.trace_id == expected


def test_claim_skip_locked_with_two_sessions(session: Session, migrated_engine: Engine) -> None:
    r1, r2 = make_recording(session), make_recording(session)
    j1 = queue.enqueue(session, JobKind.transcribe, r1.id)
    j2 = queue.enqueue(session, JobKind.transcribe, r2.id)
    session.commit()
    with Session(migrated_engine) as other:
        other.execute(select(Job).where(Job.id == j1.id).with_for_update())  # holds the first row's lock
        got = queue.claim(session, JobKind.transcribe, lease_s=60)
        assert got is not None and got.id == j2.id
        other.rollback()


def test_heartbeat_extends_lease(session: Session) -> None:
    rec = make_recording(session)
    queue.enqueue(session, JobKind.transcribe, rec.id)
    session.commit()
    job = queue.claim(session, JobKind.transcribe, lease_s=10)
    assert job is not None and job.lease_until is not None
    before = job.lease_until
    queue.heartbeat(session, job.id, job.attempts, 600)
    assert _reload(session, job.id).lease_until > before + timedelta(seconds=300)  # type: ignore[operator]


def test_heartbeat_ignores_non_running_job(session: Session) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.tag, JobStatus.done)
    session.commit()
    with pytest.raises(queue.StaleClaim):
        queue.heartbeat(session, job.id, job.attempts, 600)
    assert _reload(session, job.id).lease_until is None


def test_long_job_keeps_its_lease(session: Session, migrated_engine: Engine) -> None:
    rec = make_recording(session)
    queue.enqueue(session, JobKind.transcribe, rec.id)
    session.commit()
    job = queue.claim(session, JobKind.transcribe, lease_s=1)
    assert job is not None
    factory = sessionmaker(migrated_engine, expire_on_commit=False)
    with queue.Heartbeat(factory, job.id, job.attempts, lease_s=1, interval_s=0.2):
        time.sleep(2.2)  # more than twice the lease
        assert queue.reap_expired(session) == 0
        session.rollback()
    assert _reload(session, job.id).status == "running"


def test_without_heartbeat_the_lease_expires(session: Session) -> None:
    rec = make_recording(session)
    queue.enqueue(session, JobKind.transcribe, rec.id)
    session.commit()
    job = queue.claim(session, JobKind.transcribe, lease_s=1)
    assert job is not None
    time.sleep(1.2)
    assert queue.reap_expired(session) == 1


def test_heartbeat_survives_errors_and_double_stop() -> None:
    calls: list[int] = []

    class Boom:
        def __call__(self) -> Session:
            calls.append(1)
            raise RuntimeError("db down")

    hb = queue.Heartbeat(Boom(), 1, 1, 10, 0.05)  # type: ignore[arg-type]
    hb.start()
    time.sleep(0.3)
    hb.stop()
    hb.stop()
    assert len(calls) >= 2


def test_complete(session: Session) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.tag, JobStatus.running, attempts=1)
    queue.complete(session, job.id, 1)
    session.commit()
    j = _reload(session, job.id)
    assert (j.status, j.lease_until, j.error_code) == ("done", None, None)


def test_fail_keeps_attempts(session: Session) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.tag, JobStatus.running, attempts=2)
    queue.fail(session, job.id, 2, ErrorCode.auth_error, "bad key")
    session.commit()
    j = _reload(session, job.id)
    assert (j.status, j.attempts, j.error_code, j.last_error) == ("failed", 2, "auth_error", "bad key")


def test_requeue_with_backoff(session: Session) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.tag, JobStatus.running, attempts=1)
    queue.requeue(session, job.id, 1, "llm_unavailable", "timeout", 120)
    session.commit()
    j = _reload(session, job.id)
    assert j.status == "queued" and j.error_code == "llm_unavailable"
    assert j.run_after > datetime.now(UTC) + timedelta(seconds=100)
    assert queue.claim(session, JobKind.tag, lease_s=10) is None


def test_defer_gives_back_the_attempt(session: Session) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.transcribe, JobStatus.running, attempts=2)
    queue.defer(session, job.id, 2, "model_download_failed", "offline", 60)
    session.commit()
    j = _reload(session, job.id)
    assert (j.status, j.attempts, j.error_code, j.last_error) == ("queued", 1, "model_download_failed", "offline")
    assert j.lease_until is None and j.run_after > datetime.now(UTC) + timedelta(seconds=50)


def test_defer_never_goes_below_zero_and_rejects_stale(session: Session) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.transcribe, JobStatus.running, attempts=0)
    queue.defer(session, job.id, 0, "model_download_failed", "x", 1)
    assert _reload(session, job.id).attempts == 0
    job2 = make_job(session, make_recording(session), JobKind.transcribe, JobStatus.running, attempts=2)
    with pytest.raises(queue.StaleClaim):
        queue.defer(session, job2.id, 1, "model_download_failed", "x", 1)


def test_fail_or_requeue_exhausts_to_failed(session: Session) -> None:
    rec = make_recording(session)
    queue.enqueue(session, JobKind.tag, rec.id)
    session.commit()
    delays = []
    for attempt in (1, 2, 3):
        session.execute(update(Job).values(run_after=datetime.now(UTC) - timedelta(seconds=1)))
        session.commit()
        job = queue.claim(session, JobKind.tag, lease_s=10)
        assert job is not None and job.attempts == attempt
        requeued = queue.fail_or_requeue(session, job.id, job.attempts, ErrorCode.llm_unavailable, "boom", base_s=10)
        session.commit()
        j = _reload(session, job.id)
        if attempt < 3:
            assert requeued and j.status == "queued"
            delays.append(round((j.run_after - datetime.now(UTC)).total_seconds() / 10))
        else:
            assert not requeued and j.status == "failed"
    assert delays == [1, 2]


def test_retry_resets_attempts_keeps_last_error(session: Session) -> None:
    rec = make_recording(session)
    job = make_job(
        session, rec, JobKind.tag, JobStatus.failed, attempts=3, error_code="llm_unavailable", last_error="boom"
    )
    out = queue.retry(session, job.id)
    session.commit()
    assert out.id == job.id
    j = _reload(session, job.id)
    assert (j.status, j.attempts, j.error_code, j.last_error) == ("queued", 0, None, "boom")
    assert j.run_after <= datetime.now(UTC)
    claimed = queue.claim(session, JobKind.tag, lease_s=10)
    assert claimed is not None and claimed.id == job.id


def test_reaper_requeues_expired_and_fails_running_transcript(session: Session) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.transcribe, JobStatus.running, attempts=1)
    t = make_transcript(session, rec, TranscriptStatus.running)
    session.commit()
    _expire(session, job.id)
    assert queue.reap_expired(session) == 1
    session.commit()
    j = _reload(session, job.id)
    assert (j.status, j.error_code, j.lease_until) == ("queued", "lease_expired", None)
    assert j.last_error
    session.expire_all()
    tr = session.get_one(Transcript, t.id)
    assert (tr.status, tr.error_code) == ("failed", "lease_expired")


def test_reaper_leaves_tag_job_transcripts_alone(session: Session) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.tag, JobStatus.running)
    t = make_transcript(session, rec, TranscriptStatus.done)
    session.commit()
    _expire(session, job.id)
    assert queue.reap_expired(session) == 1
    session.commit()
    session.expire_all()
    assert session.get_one(Transcript, t.id).status == "done"


def test_reaper_ignores_live_leases_and_other_states(session: Session) -> None:
    rec = make_recording(session)
    live = make_job(session, rec, JobKind.transcribe, JobStatus.running)
    live.lease_until = datetime.now(UTC) + timedelta(minutes=5)
    make_job(session, rec, JobKind.tag, JobStatus.queued)
    session.commit()
    assert queue.reap_expired(session) == 0
    assert queue.reap_expired(session, now=datetime.now(UTC) + timedelta(minutes=10)) == 1


def test_recording_row_untouched_by_queue(session: Session) -> None:
    rec = make_recording(session)
    queue.enqueue(session, JobKind.tag, rec.id)
    session.commit()
    assert session.scalars(select(Recording.id)).all() == [rec.id]
    assert session.execute(text("select count(*) from jobs")).scalar() == 1


def test_enqueue_conflict_is_a_no_op_across_sessions(session: Session, migrated_engine: Engine) -> None:
    rec = make_recording(session)
    session.commit()
    first = queue.enqueue(session, JobKind.transcribe, rec.id)
    session.commit()
    with Session(migrated_engine, expire_on_commit=False) as other:
        again = queue.enqueue(other, JobKind.transcribe, rec.id)
        other.commit()
    assert again.id == first.id
    assert session.execute(text("select count(*) from jobs")).scalar() == 1


def test_active_unique_index_rejects_direct_duplicate(session: Session) -> None:
    rec = make_recording(session)
    make_job(session, rec, JobKind.tag, JobStatus.queued)
    session.commit()
    with pytest.raises(IntegrityError, match="uq_jobs_active"):
        make_job(session, rec, JobKind.tag, JobStatus.running)
    session.rollback()


@pytest.mark.parametrize("status", [JobStatus.failed, JobStatus.done])
def test_finished_job_does_not_block_enqueue(session: Session, status: JobStatus) -> None:
    rec = make_recording(session)
    old = make_job(session, rec, JobKind.tag, status)
    new = queue.enqueue(session, JobKind.tag, rec.id)
    assert new.id != old.id and new.status == "queued"


def test_stale_claim_cannot_touch_a_newer_claim(session: Session, migrated_engine: Engine) -> None:
    rec = make_recording(session)
    queue.enqueue(session, JobKind.tag, rec.id)
    session.commit()
    old = queue.claim(session, JobKind.tag, lease_s=10)
    assert old is not None
    old_id, old_attempts = old.id, old.attempts
    _expire(session, old_id)
    assert queue.reap_expired(session) == 1
    session.commit()
    with Session(migrated_engine, expire_on_commit=False) as other:
        new = queue.claim(other, JobKind.tag, lease_s=600)
        assert new is not None and new.id == old_id and new.attempts == old_attempts + 1
    before = _reload(session, old_id).lease_until
    with pytest.raises(queue.StaleClaim):
        queue.heartbeat(session, old_id, old_attempts, 9999)
    for call in (
        lambda: queue.complete(session, old_id, old_attempts),
        lambda: queue.fail(session, old_id, old_attempts, ErrorCode.auth_error, "x"),
        lambda: queue.fail_or_requeue(session, old_id, old_attempts, ErrorCode.auth_error, "x"),
    ):
        with pytest.raises(queue.StaleClaim):
            call()
        session.rollback()
    j = _reload(session, old_id)
    assert (j.status, j.attempts, j.lease_until, j.error_code) == ("running", old_attempts + 1, before, "lease_expired")


def test_retry_generates_a_new_claim_token_even_when_attempts_repeat(session: Session) -> None:
    rec = make_recording(session)
    job = queue.enqueue(session, JobKind.transcribe, rec.id)
    session.commit()
    old = queue.claim(session, JobKind.transcribe, lease_s=10)
    assert old is not None and old.claim_token is not None
    old_attempts, old_token = old.attempts, old.claim_token
    queue.fail(session, old.id, old_attempts, ErrorCode.transcribe_error, "exhausted", old_token)
    queue.retry(session, old.id)
    session.commit()
    new = queue.claim(session, JobKind.transcribe, lease_s=10)
    assert new is not None and new.claim_token is not None
    assert new.id == job.id and new.attempts == old_attempts
    assert new.claim_token != old_token

    with pytest.raises(queue.StaleClaim):
        queue.heartbeat(session, old.id, old_attempts, 9999, claim_token=old_token)
    session.rollback()
    for call in (
        lambda: queue.complete(session, old.id, old_attempts, claim_token=old_token),
        lambda: queue.fail(session, old.id, old_attempts, ErrorCode.transcribe_error, "stale", old_token),
        lambda: queue.fail_or_requeue(
            session, old.id, old_attempts, ErrorCode.transcribe_error, "stale", claim_token=old_token
        ),
    ):
        with pytest.raises(queue.StaleClaim):
            call()
        session.rollback()


def test_heartbeat_thread_stops_on_stale_claim(session: Session, migrated_engine: Engine) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.tag, JobStatus.running, attempts=2)
    session.commit()
    factory = sessionmaker(migrated_engine, expire_on_commit=False)
    with queue.Heartbeat(factory, job.id, 1, lease_s=10, interval_s=0.05) as hb:
        time.sleep(0.4)
    assert hb.stale


def test_reaper_fails_job_at_max_attempts(session: Session) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.transcribe, JobStatus.running, attempts=3, max_attempts=3)
    t = make_transcript(session, rec, TranscriptStatus.running)
    session.commit()
    _expire(session, job.id)
    assert queue.reap_expired(session) == 1
    session.commit()
    j = _reload(session, job.id)
    assert (j.status, j.error_code, j.lease_until, j.attempts) == ("failed", "lease_expired", None, 3)
    assert queue.claim(session, JobKind.transcribe, lease_s=10) is None
    assert session.get_one(Transcript, t.id).status == "failed"


def test_reaper_requeues_below_max_attempts(session: Session) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.transcribe, JobStatus.running, attempts=2, max_attempts=3)
    session.commit()
    _expire(session, job.id)
    assert queue.reap_expired(session) == 1
    session.commit()
    j = _reload(session, job.id)
    assert (j.status, j.error_code) == ("queued", "lease_expired")


def test_reaper_gives_an_exhausted_tag_job_of_a_replaced_transcript_a_fresh_attempt(session: Session) -> None:
    # Copilot on PR 52: a tag worker dying on its last attempt after a re-transcription switch failed the job while it
    # named the superseded transcript, and the new transcript was never tagged.
    rec = make_recording(session)
    old = make_transcript(session, rec, TranscriptStatus.superseded)
    new = make_transcript(session, rec, TranscriptStatus.done)
    job = make_job(session, rec, JobKind.tag, JobStatus.running, attempts=3, max_attempts=3, transcript_id=old.id)
    session.commit()
    _expire(session, job.id)
    assert queue.reap_expired(session) == 1
    session.commit()
    j = _reload(session, job.id)
    assert (j.status, j.transcript_id, j.attempts, j.error_code, j.lease_until) == ("queued", new.id, 0, None, None)


def test_reaper_fails_an_exhausted_tag_job_of_a_current_transcript(session: Session) -> None:
    rec = make_recording(session)
    t = make_transcript(session, rec, TranscriptStatus.done)
    job = make_job(session, rec, JobKind.tag, JobStatus.running, attempts=3, max_attempts=3, transcript_id=t.id)
    session.commit()
    _expire(session, job.id)
    assert queue.reap_expired(session) == 1
    session.commit()
    j = _reload(session, job.id)
    assert (j.status, j.transcript_id, j.error_code) == ("failed", t.id, "lease_expired")
