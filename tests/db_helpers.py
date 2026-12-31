# SPDX-License-Identifier: AGPL-3.0-or-later
"""Row builders shared by the database tests, and a probe for tests that run two sessions against each other."""

import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from voiceintake.db.enums import (
    Bucket,
    JobKind,
    JobStatus,
    RecordingOrigin,
    RecordingStatus,
    ReviewAction,
    SuggestionStatus,
    TranscriptStatus,
)
from voiceintake.db.models import (
    Category,
    ClassifierVersion,
    Job,
    Recording,
    Review,
    TagSuggestion,
    Transcript,
)


def make_recording(session: Session, **kw: object) -> Recording:
    rid = uuid.uuid7()
    values: dict[str, object] = {
        "id": rid,
        "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
        "size_bytes": 10,
        "original_name": "261109_1647.mp3",
        "source_folder": "Thoughts",
        "device_path": "REC_FILE/Thoughts/261109_1647.mp3",
        "raw_path": f"raw-data/{rid}.mp3",
        "origin": RecordingOrigin.device.value,
        "status": RecordingStatus.verified.value,
        "verified_at": datetime.now(UTC),
    }
    values.update(kw)
    rec = Recording(**values)
    session.add(rec)
    session.flush()
    return rec


def make_job(session: Session, rec: Recording, kind: JobKind, status: JobStatus, **kw: object) -> Job:
    job = Job(kind=kind.value, recording_id=rec.id, status=status.value, **kw)
    session.add(job)
    session.flush()
    return job


def make_transcript(session: Session, rec: Recording, status: TranscriptStatus, **kw: object) -> Transcript:
    if status is TranscriptStatus.superseded:  # the CHECK wants a reason on a superseded row, and only on one
        kw.setdefault("supersede_reason", "model switch: test")
    t = Transcript(recording_id=rec.id, status=status.value, **kw)
    session.add(t)
    session.flush()
    return t


def make_suggestion(
    session: Session,
    transcript: Transcript,
    status: SuggestionStatus,
    *,
    category: Category | None = None,
    category_version: int | None = None,
    bucket: Bucket = Bucket.high,
    **kw: Any,
) -> TagSuggestion:
    """A suggestion on its own new classifier version.

    With `category`, it is the suggestion's best category, at `category_version` (default: the category's current one).
    """
    cv = ClassifierVersion(
        fingerprint=uuid.uuid4().hex + uuid.uuid4().hex,
        provider="anthropic",
        model="m",
        prompt_template="p",
        n_chars=10,
        schema_version=1,
        category_snapshot=[],
    )
    session.add(cv)
    session.flush()
    values: dict[str, object] = {}
    if category is not None:
        values["best_category_id"] = category.id
        values["best_category_version"] = category.version if category_version is None else category_version
    values.update(kw)
    s = TagSuggestion(
        transcript_id=transcript.id,
        classifier_version_id=cv.id,
        bucket=bucket.value,
        status=status.value,
        **values,
    )
    session.add(s)
    session.flush()
    return s


def make_pending_suggestion(
    session: Session, category: Category, *, category_version: int | None = None, **kw: Any
) -> TagSuggestion:
    """A new recording with a `done` transcript and a `pending` suggestion for `category` (see `make_suggestion`)."""
    transcript = make_transcript(session, make_recording(session), TranscriptStatus.done)
    return make_suggestion(
        session, transcript, SuggestionStatus.pending, category=category, category_version=category_version, **kw
    )


def seed_category(session: Session, name: str = "Journal") -> Category:
    return session.scalars(select(Category).where(Category.name == name)).one()


def make_review(
    session: Session,
    suggestion: TagSuggestion,
    action: ReviewAction = ReviewAction.accept,
    *,
    category: Category | None = None,
    **kw: Any,
) -> Review:
    """A review row only (no assignment on the recording; see `assign`). `category` is the final category."""
    values: dict[str, object] = {}
    if category is not None:
        values["final_category_id"] = category.id
        values["final_category_version"] = category.version
    values.update(kw)
    review = Review(suggestion_id=suggestion.id, action=action.value, **values)
    session.add(review)
    session.flush()
    return review


def assign(session: Session, rec: Recording, suggestion: TagSuggestion, category: Category) -> Review:
    review = Review(suggestion_id=suggestion.id, action=ReviewAction.accept.value, final_category_id=category.id)
    session.add(review)
    session.flush()
    rec.category_id = category.id
    rec.category_version = category.version
    rec.assigned_review_id = review.id
    rec.assigned_at = datetime.now(UTC)
    session.flush()
    return review


def wait_for_lock_wait(engine: Engine, *, waiting: int = 1, timeout_s: float = 10.0) -> None:
    """Block until `waiting` backends of this database are waiting for a lock held by another transaction.

    A two-session test starts the second session in a thread, calls this, and only then lets the first one commit or
    roll back, so the second session is known to be queued behind the first (no sleeps, no race on thread start).
    """
    deadline = time.monotonic() + timeout_s
    query = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
    )
    while time.monotonic() < deadline:
        with engine.connect() as conn:
            if (conn.scalar(query) or 0) >= waiting:
                return
        time.sleep(0.02)
    raise TimeoutError(f"no backend started waiting for a lock within {timeout_s}s")
