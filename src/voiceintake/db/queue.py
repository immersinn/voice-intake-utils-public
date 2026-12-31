# SPDX-License-Identifier: AGPL-3.0-or-later
"""In-Postgres job queue (design D8): enqueue, claim with SKIP LOCKED, lease heartbeat, retry and reaper."""

import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta
from types import TracebackType
from typing import Self

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from voiceintake.config import get_settings
from voiceintake.db.enums import ErrorCode, JobKind, JobStatus, TranscriptStatus
from voiceintake.db.models import Job, Transcript
from voiceintake.telemetry import current_trace_id

BACKOFF_BASE_S = 30
log = logging.getLogger(__name__)


class StaleClaim(Exception):
    """The job is no longer running under the claim (`attempts` value) the caller holds: it was reaped and reclaimed."""


def _code(error_code: ErrorCode | str) -> str:
    return str(error_code)


def _lease(lease_s: float) -> timedelta:
    return timedelta(seconds=lease_s)


def enqueue(
    session: Session,
    kind: JobKind,
    recording_id: uuid.UUID,
    *,
    transcript_id: uuid.UUID | None = None,
    run_after: datetime | None = None,
) -> Job:
    """Queue a job; if a queued or running job of that kind exists for the recording, return it instead.

    Race-safe: the partial unique index `uq_jobs_active` makes a concurrent second insert a no-op.
    """
    active = [JobStatus.queued.value, JobStatus.running.value]
    values: dict[str, object] = {
        "kind": kind.value,
        "recording_id": recording_id,
        "transcript_id": transcript_id,
        "status": JobStatus.queued.value,
        "attempts": 0,
        "max_attempts": get_settings().JOB_MAX_ATTEMPTS,
        "trace_id": current_trace_id(),
    }
    if run_after is not None:
        values["run_after"] = run_after
    stmt = (
        pg_insert(Job)
        .values(**values)
        .on_conflict_do_nothing(
            index_elements=[Job.recording_id, Job.kind], index_where=text("status IN ('queued', 'running')")
        )
        .returning(Job.id)
    )
    for _ in range(3):  # a rival job may finish between the conflict and the lookup; then insert again
        job_id = session.execute(stmt).scalar_one_or_none()
        if job_id is None:
            job_id = session.scalars(
                select(Job.id)
                .where(Job.kind == kind.value, Job.recording_id == recording_id, Job.status.in_(active))
                .order_by(Job.id)
                .limit(1)
            ).first()
        if job_id is not None:
            return session.execute(
                select(Job).where(Job.id == job_id).execution_options(populate_existing=True)
            ).scalar_one()
    raise RuntimeError("enqueue could not insert or find an active job")  # pragma: no cover -- needs a hot race


def claim(session: Session, kind: JobKind, *, lease_s: float) -> Job | None:
    """Claim the oldest runnable job of `kind` (FOR UPDATE SKIP LOCKED) and commit."""
    job = session.scalars(
        select(Job)
        .where(Job.kind == kind.value, Job.status == JobStatus.queued.value, Job.run_after <= func.now())
        .order_by(Job.run_after, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).first()
    if job is None:
        session.rollback()
        return None
    job.status = JobStatus.running.value
    job.attempts += 1
    job.claim_token = uuid.uuid4()
    job.lease_until = datetime.now(UTC) + _lease(lease_s)
    trace_id = current_trace_id()
    if trace_id is not None:
        job.trace_id = trace_id
    session.commit()
    return job


def heartbeat(
    session: Session, job_id: int, attempts: int, lease_s: float, claim_token: uuid.UUID | None = None
) -> None:
    """Extend the lease of a running job and commit; the token identifies this claim generation.

    Raises StaleClaim if the job is no longer running under that claim.
    """
    conditions = [Job.id == job_id, Job.status == JobStatus.running.value, Job.attempts == attempts]
    if claim_token is not None:
        conditions.append(Job.claim_token == claim_token)
    result = session.execute(update(Job).where(*conditions).values(lease_until=datetime.now(UTC) + _lease(lease_s)))
    session.commit()
    if result.rowcount == 0:  # type: ignore[attr-defined]
        raise StaleClaim(f"job {job_id} is no longer claimed with attempts={attempts}")


class Heartbeat:
    """Background thread that extends a job's lease every `interval_s` while the job runs."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        job_id: int,
        attempts: int,
        lease_s: float,
        interval_s: float,
        claim_token: uuid.UUID | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._job_id = job_id
        self._attempts = attempts
        self._claim_token = claim_token
        self.stale = False
        self._lease_s = lease_s
        self._interval_s = interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"heartbeat-{job_id}", daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(self._interval_s):
            try:
                with self._session_factory() as session:
                    heartbeat(
                        session,
                        self._job_id,
                        self._attempts,
                        self._lease_s,
                        claim_token=self._claim_token,
                    )
            except StaleClaim:  # the job was reaped and reclaimed: stop extending someone else's lease
                self.stale = True
                log.warning("heartbeat for job %s stopped: claim is stale", self._job_id)
                return
            except Exception:  # a missed beat must not kill the job; the next beat retries
                log.warning("heartbeat for job %s failed", self._job_id, exc_info=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.stop()


def lock_claim(session: Session, job_id: int, attempts: int, claim_token: uuid.UUID | None = None) -> Job:
    """Lock the job row if it is still running under the claim, else raise StaleClaim."""
    conditions = [Job.id == job_id, Job.status == JobStatus.running.value, Job.attempts == attempts]
    if claim_token is not None:
        conditions.append(Job.claim_token == claim_token)
    job = session.execute(select(Job).where(*conditions).with_for_update()).scalar_one_or_none()
    if job is None:
        raise StaleClaim(f"job {job_id} is no longer claimed with attempts={attempts}")
    return job


def complete(session: Session, job_id: int, attempts: int, claim_token: uuid.UUID | None = None) -> None:
    job = lock_claim(session, job_id, attempts, claim_token)
    job.status = JobStatus.done.value
    job.lease_until = None
    job.error_code = None
    session.flush()


def defer(
    session: Session,
    job_id: int,
    attempts: int,
    error_code: ErrorCode | str,
    message: str,
    delay_s: float,
    claim_token: uuid.UUID | None = None,
) -> None:
    """Requeue to run after `delay_s` and give the attempt back: the claim never got to run (e.g. no engine)."""
    job = lock_claim(session, job_id, attempts, claim_token)
    job.status = JobStatus.queued.value
    job.attempts = max(job.attempts - 1, 0)
    job.lease_until = None
    job.error_code = _code(error_code)
    job.last_error = message
    job.run_after = datetime.now(UTC) + timedelta(seconds=delay_s)
    session.flush()


def fail(
    session: Session,
    job_id: int,
    attempts: int,
    error_code: ErrorCode | str,
    message: str,
    claim_token: uuid.UUID | None = None,
) -> None:
    """Mark the job failed (attempts are kept)."""
    job = lock_claim(session, job_id, attempts, claim_token)
    job.status = JobStatus.failed.value
    job.lease_until = None
    job.error_code = _code(error_code)
    job.last_error = message
    session.flush()


def requeue(
    session: Session,
    job_id: int,
    attempts: int,
    error_code: ErrorCode | str,
    message: str,
    backoff_s: float,
    claim_token: uuid.UUID | None = None,
) -> None:
    job = lock_claim(session, job_id, attempts, claim_token)
    job.status = JobStatus.queued.value
    job.lease_until = None
    job.error_code = _code(error_code)
    job.last_error = message
    job.run_after = datetime.now(UTC) + timedelta(seconds=backoff_s)
    session.flush()


def fail_or_requeue(
    session: Session,
    job_id: int,
    attempts: int,
    error_code: ErrorCode | str,
    message: str,
    *,
    base_s: float = BACKOFF_BASE_S,
    claim_token: uuid.UUID | None = None,
) -> bool:
    """Requeue with backoff `base_s * 2**(attempts-1)` while `attempts < max_attempts`, else fail. True if requeued."""
    job = lock_claim(session, job_id, attempts, claim_token)
    if job.attempts < job.max_attempts:
        requeue(
            session, job_id, attempts, error_code, message, base_s * 2 ** (job.attempts - 1), claim_token=claim_token
        )
        return True
    fail(session, job_id, attempts, error_code, message, claim_token=claim_token)
    return False


def retry(session: Session, job_id: int) -> Job:
    """User retry: back to queued with attempts reset; `last_error` is kept, `error_code` cleared."""
    job = session.execute(select(Job).where(Job.id == job_id).with_for_update()).scalar_one()
    job.status = JobStatus.queued.value
    job.attempts = 0
    job.run_after = datetime.now(UTC)
    job.lease_until = None
    job.error_code = None
    session.flush()
    return job


def requeue_for_current_transcript(session: Session, job: Job, now: datetime) -> bool:
    """Re-point a tag job that names a replaced transcript at the recording's current `done` one and queue it afresh.

    True if it did. No attempts are used and no error is kept: they were about the old text (design row 30). The caller
    holds the job row lock.
    """
    if job.kind != JobKind.tag.value or job.transcript_id is None:
        return False
    named = session.scalar(select(Transcript.status).where(Transcript.id == job.transcript_id))
    if named == TranscriptStatus.done.value:
        return False
    current = session.scalar(
        select(Transcript.id).where(
            Transcript.recording_id == job.recording_id, Transcript.status == TranscriptStatus.done.value
        )
    )
    if current is None:
        return False
    job.transcript_id = current
    job.status = JobStatus.queued.value
    job.attempts = 0
    job.lease_until = None
    job.error_code = None
    job.last_error = None
    job.run_after = now
    session.flush()
    return True


def reap_expired(session: Session, *, now: datetime | None = None) -> int:
    """Requeue running jobs whose lease expired (fail them once `max_attempts` is used up).

    The stale running transcript of a transcribe job is failed either way.
    """
    cutoff = now if now is not None else datetime.now(UTC)
    jobs = session.scalars(
        select(Job)
        .where(Job.status == JobStatus.running.value, Job.lease_until < cutoff)
        .order_by(Job.id)
        .with_for_update(skip_locked=True)
    ).all()
    for job in jobs:
        if job.kind == JobKind.transcribe.value:
            session.execute(
                update(Transcript)
                .where(Transcript.recording_id == job.recording_id, Transcript.status == TranscriptStatus.running.value)
                .values(status=TranscriptStatus.failed.value, error_code=ErrorCode.lease_expired.value)
            )
        if job.attempts >= job.max_attempts and requeue_for_current_transcript(session, job, cutoff):
            # a tag job of a transcript a re-transcription replaced: the new one still needs its tag (Copilot on PR 52)
            continue
        job.lease_until = None
        job.error_code = ErrorCode.lease_expired.value
        if job.attempts >= job.max_attempts:
            job.status = JobStatus.failed.value
            job.last_error = "lease expired; worker presumed dead; attempts exhausted"
        else:
            job.status = JobStatus.queued.value
            job.last_error = "lease expired; worker presumed dead"
            job.run_after = cutoff
    session.flush()
    return len(jobs)
