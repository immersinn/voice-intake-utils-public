# SPDX-License-Identifier: AGPL-3.0-or-later
"""Re-tagging after a re-transcription (adopt-fluid-speech-pro, task 4; design D4, rows 2, 3, 16 and 30).

The switch from transcript version 2 to 3 is set up directly in the database (what `_finish` in `worker/transcribe.py`
commits), so these tests depend on the tag worker only. Nothing here reaches the Claude API.
"""

import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from db_helpers import assign, make_suggestion, make_transcript, seed_category, wait_for_lock_wait
from pydantic import SecretStr
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker
from tag_helpers import TagCase, category_key, make_classifier, queue_tag, write_transcript_json
from tagging.fake_llm import classification

from voiceintake.config import Settings
from voiceintake.db import queue
from voiceintake.db.enums import JobKind, JobStatus, SuggestionStatus, TranscriptStatus
from voiceintake.db.models import Job, Recording, TagSuggestion, Transcript
from voiceintake.tagging.errors import InvalidOutput, LlmUnavailable
from voiceintake.tagging.graph import Classifier, ClassifierInput
from voiceintake.tagging.schema import ClassificationResult
from voiceintake.worker import tag as tag_module
from voiceintake.worker.tag import process_one_tag

JOIN_TIMEOUT_S = 30.0


@pytest.fixture
def factory(session: Session) -> sessionmaker[Session]:
    return sessionmaker(session.get_bind(), expire_on_commit=False)


@pytest.fixture
def tag_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"ANTHROPIC_API_KEY": SecretStr("test-key")})


def _classifier(session: Session) -> Classifier:
    return make_classifier([classification(category_key(session, "Journal"), 0.9)] * 4)[0]


def _run(factory: sessionmaker[Session], classifier: Classifier, settings: Settings) -> bool:
    return process_one_tag(factory, classifier, settings, transcripts_dir=Path(settings.TRANSCRIPTS_DIR))


def _switch(
    session: Session, case: TagCase, settings: Settings, *, new_done: bool = True, repoint: bool = True
) -> Transcript | None:
    """What the re-transcription commits: version 2 `superseded` (files under `_superseded/`), version 3 `done`, and a
    queued `tag` job of the recording pointed at version 3."""
    root = Path(settings.TRANSCRIPTS_DIR)
    old = session.get_one(Transcript, case.transcript.id)
    moved = write_transcript_json(root / "_superseded", f"{case.recording.id}.v2", "version two text")
    old.json_path = str(moved)
    old.md_path = str(moved.with_suffix(".md"))
    old.status = TranscriptStatus.superseded.value
    old.supersede_reason = "model switch: test"
    session.flush()
    new = None
    if new_done:
        path = write_transcript_json(root, str(case.recording.id), "version three text")
        new = make_transcript(session, case.recording, TranscriptStatus.done, version=3, json_path=str(path))
        for job in session.scalars(
            select(Job).where(
                Job.recording_id == case.recording.id, Job.kind == JobKind.tag.value, Job.status == "queued"
            )
        ):
            if not repoint:
                break
            job.transcript_id = new.id
    session.commit()
    return new


def _suggestions(session: Session, rec: Recording) -> dict[uuid.UUID, str]:
    session.expire_all()
    rows = session.execute(
        select(TagSuggestion.id, TagSuggestion.status)
        .join(Transcript, Transcript.id == TagSuggestion.transcript_id)
        .where(Transcript.recording_id == rec.id)
    )
    return dict(rows.all())


def _pending(session: Session, rec: Recording) -> list[TagSuggestion]:
    session.expire_all()
    return list(
        session.scalars(
            select(TagSuggestion)
            .join(Transcript, Transcript.id == TagSuggestion.transcript_id)
            .where(Transcript.recording_id == rec.id, TagSuggestion.status == SuggestionStatus.pending.value)
        )
    )


def _tag_jobs(session: Session, rec: Recording) -> list[Job]:
    session.expire_all()
    return list(
        session.scalars(select(Job).where(Job.recording_id == rec.id, Job.kind == JobKind.tag.value).order_by(Job.id))
    )


def _old_pending(session: Session, case: TagCase) -> TagSuggestion:
    s1 = make_suggestion(session, case.transcript, SuggestionStatus.pending, category=seed_category(session, "Journal"))
    session.commit()
    return s1


class Switching:
    """A classifier that commits the switch while the model call runs (before the store), then answers as `inner`."""

    def __init__(self, inner: Classifier, switch: Callable[[], Any]) -> None:
        self.inner, self.switch = inner, switch

    def run(self, inp: ClassifierInput) -> ClassificationResult:
        self.switch()
        return self.inner.run(inp)


# --- S1 superseded when S2 is stored (design rows 2, 3) --------------------------------------------------------------


def test_the_new_suggestion_supersedes_a_pending_one_of_an_older_transcript(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    s1 = _old_pending(session, case)
    new = _switch(session, case, tag_settings)
    assert new is not None
    assert _pending(session, case.recording)[0].id == s1.id  # until S2 exists, S1 is still the one pending

    assert _run(factory, _classifier(session), tag_settings)
    (s2,) = _pending(session, case.recording)
    assert (s2.id != s1.id, s2.transcript_id) == (True, new.id)
    assert _suggestions(session, case.recording)[s1.id] == "superseded"
    assert [j.status for j in _tag_jobs(session, case.recording)] == ["done"]  # the re-pointed job, tagged once
    assert not _run(factory, _classifier(session), tag_settings)


def test_s1_stays_pending_when_the_version_3_tag_job_fails_with_auth_error(
    session: Session, factory: sessionmaker[Session], settings: Settings
) -> None:
    case = queue_tag(session, settings)
    s1 = _old_pending(session, case)
    _switch(session, case, settings)
    no_key = settings.model_copy(update={"ANTHROPIC_API_KEY": None})
    assert _run(factory, _classifier(session), no_key)
    (job,) = _tag_jobs(session, case.recording)
    assert (job.status, job.error_code) == (JobStatus.failed.value, "auth_error")
    assert [s.id for s in _pending(session, case.recording)] == [s1.id]


def test_reviewed_while_re_transcribing_leaves_the_assignment_and_s2_arrives_pending(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    s1 = _old_pending(session, case)
    journal = seed_category(session, "Journal")
    s1.status = SuggestionStatus.reviewed.value  # accepted while the re-transcription ran
    review = assign(session, case.recording, s1, journal)
    session.commit()
    _switch(session, case, tag_settings)

    assert _run(factory, _classifier(session), tag_settings)
    session.expire_all()
    (s2,) = _pending(session, case.recording)
    assert s2.id != s1.id
    rec = session.get_one(Recording, case.recording.id)
    assert (rec.category_id, rec.assigned_review_id) == (journal.id, review.id)
    assert session.get_one(TagSuggestion, s1.id).status == "reviewed"


# --- a tag job for a replaced transcript (rows 16, 30) ----------------------------------------------------------------


def test_a_version_2_job_finishing_after_the_switch_stores_nothing_and_queues_version_3(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    s1 = _old_pending(session, case)
    switched: list[Transcript | None] = []
    classifier = Switching(_classifier(session), lambda: switched.append(_switch(_fresh(factory), case, tag_settings)))
    # the job is running (claimed) with version 2 when the switch commits, so the switch has nothing queued to re-point
    assert _run(factory, classifier, tag_settings)  # type: ignore[arg-type]
    (new,) = switched
    assert new is not None

    assert [s.id for s in _pending(session, case.recording)] == [s1.id]  # nothing stored for version 2
    first, second = _tag_jobs(session, case.recording)
    assert (first.status, second.status, second.transcript_id) == ("done", "queued", new.id)

    assert _run(factory, _classifier(session), tag_settings)  # version 3 is tagged, once
    (s2,) = _pending(session, case.recording)
    assert s2.transcript_id == new.id
    assert _suggestions(session, case.recording)[s1.id] == "superseded"
    assert not _run(factory, _classifier(session), tag_settings)


def _fresh(factory: sessionmaker[Session]) -> Session:
    return factory()


def test_a_switch_holding_the_recording_lock_commits_before_the_store_takes_its_own(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    """The switch holds the recording lock (FOR UPDATE) while the store waits for its share lock; once the switch
    commits, the store sees version 2 replaced. Deterministic: a held lock and a waiter seen in `pg_locks`."""
    case = queue_tag(session, tag_settings)
    s1 = _old_pending(session, case)
    holder = factory()
    locked, outcome = threading.Event(), list[bool]()

    # the switch commits, which releases the lock, so the hook takes the recording lock again once it is done
    def classify_hook() -> None:
        _switch(holder, case, tag_settings)  # version 3 exists, committed
        holder.scalar(select(Recording.id).where(Recording.id == case.recording.id).with_for_update())
        locked.set()

    classifier = Switching(_classifier(session), classify_hook)
    worker = threading.Thread(
        target=lambda: outcome.append(_run(factory, classifier, tag_settings)),  # type: ignore[arg-type]
        daemon=True,
    )
    worker.start()
    assert locked.wait(JOIN_TIMEOUT_S)
    wait_for_lock_wait(cast(Engine, session.get_bind()))  # the store waits for its share lock
    holder.commit()
    worker.join(JOIN_TIMEOUT_S)
    assert not worker.is_alive()
    holder.close()
    assert outcome == [True]
    assert [s.id for s in _pending(session, case.recording)] == [s1.id]
    first, second = _tag_jobs(session, case.recording)
    assert (first.status, second.status) == ("done", "queued")


def test_a_store_that_commits_before_the_switch_is_superseded_by_version_3(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    assert _run(factory, _classifier(session), tag_settings)  # version 2 is tagged first
    (s_v2,) = _pending(session, case.recording)
    new = _switch(session, case, tag_settings)  # the switch commits after the store; it queues the version 3 job
    assert new is not None
    session.add(Job(kind="tag", recording_id=case.recording.id, status="queued", transcript_id=new.id, max_attempts=3))
    session.commit()

    assert _run(factory, _classifier(session), tag_settings)
    (s_v3,) = _pending(session, case.recording)
    assert (s_v3.transcript_id, _suggestions(session, case.recording)[s_v2.id]) == (new.id, "superseded")
    assert not _run(factory, _classifier(session), tag_settings)


def test_a_queued_version_2_job_re_pointed_by_the_switch_tags_version_3_once(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    new = _switch(session, case, tag_settings)
    assert new is not None
    (job,) = _tag_jobs(session, case.recording)
    assert (job.status, job.transcript_id) == ("queued", new.id)  # one active job, naming version 3
    assert _run(factory, _classifier(session), tag_settings)
    (s,) = _pending(session, case.recording)
    assert s.transcript_id == new.id
    assert not _run(factory, _classifier(session), tag_settings)


def test_a_replaced_transcript_with_no_done_successor_queues_nothing(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    classifier = Switching(_classifier(session), lambda: _switch(_fresh(factory), case, tag_settings, new_done=False))
    assert _run(factory, classifier, tag_settings)  # type: ignore[arg-type]
    assert [j.status for j in _tag_jobs(session, case.recording)] == ["done"]
    assert _suggestions(session, case.recording) == {}


# --- a job that still names the replaced transcript (design row 30) ------------------------------------------


def _due(session: Session, rec: Recording) -> None:
    """Make every queued tag job of `rec` runnable now (a requeue backs off)."""
    session.expire_all()
    for job in _tag_jobs(session, rec):
        if job.status == "queued":
            job.run_after = datetime.now(UTC)
    session.commit()


def _assert_tagged_once(session: Session, case: TagCase, new: Transcript | None) -> None:
    assert new is not None
    (s,) = _pending(session, case.recording)
    assert s.transcript_id == new.id
    jobs = _tag_jobs(session, case.recording)  # the same job, never a second one, now naming the new transcript
    assert [(j.status, j.transcript_id) for j in jobs] == [("done", new.id)]
    assert not _run_idle(session)


def _run_idle(session: Session) -> bool:
    session.expire_all()
    return any(j.status == "queued" for j in session.scalars(select(Job).where(Job.kind == "tag")))


class Unavailable:
    """A classifier whose model call commits the switch and then answers 529 (transport retries used up)."""

    def __init__(self, switch: Callable[[], Any]) -> None:
        self.switch = switch

    def run(self, inp: ClassifierInput) -> ClassificationResult:
        self.switch()
        raise LlmUnavailable("overloaded")


def test_a_529_requeue_after_the_switch_tags_the_new_transcript_once(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    switched: list[Transcript | None] = []
    failing = Unavailable(lambda: switched.append(_switch(factory(), case, tag_settings)))
    assert _run(factory, failing, tag_settings)  # type: ignore[arg-type]
    (job,) = _tag_jobs(session, case.recording)
    assert job.status == "queued"  # requeued by the failure path; it already names the current transcript
    _due(session, case.recording)

    assert _run(factory, _classifier(session), tag_settings)
    _assert_tagged_once(session, case, switched[0])


def test_a_switch_committing_between_claim_and_load_tags_the_new_transcript(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = queue_tag(session, tag_settings)
    real_claim = tag_module._claim  # noqa: SLF001 -- the seam between claim and load
    switched: list[Transcript | None] = []

    def claim_then_switch(f: sessionmaker[Session], s: Settings) -> Any:
        claimed = real_claim(f, s)
        switched.append(_switch(factory(), case, tag_settings, repoint=False))  # a running job is not re-pointed
        return claimed

    monkeypatch.setattr(tag_module, "_claim", claim_then_switch)
    assert _run(factory, _classifier(session), tag_settings)
    _assert_tagged_once(session, case, switched[0])


def test_a_reaped_lease_reclaim_tags_the_new_transcript(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    session.expire_all()
    job = session.get_one(Job, case.job.id)
    job.status, job.attempts, job.lease_until = "running", 1, datetime.now(UTC) - timedelta(seconds=5)
    session.commit()
    new = _switch(session, case, tag_settings)  # a running job is not re-pointed
    assert _tag_jobs(session, case.recording)[0].transcript_id == case.transcript.id
    session.expire_all()
    assert queue.reap_expired(session) == 1
    session.commit()

    assert _run(factory, _classifier(session), tag_settings)
    _assert_tagged_once(session, case, new)


def test_a_failed_tag_job_for_a_replaced_transcript_tags_the_new_one_on_retry(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    job = session.get_one(Job, case.job.id)
    job.status, job.error_code, job.last_error = "failed", "io_error", "no done transcript"
    session.commit()
    new = _switch(session, case, tag_settings)  # only queued jobs are re-pointed: this one still names version 2
    queue.retry(session, case.job.id)
    session.commit()

    assert _run(factory, _classifier(session), tag_settings)
    _assert_tagged_once(session, case, new)


# --- terminal failures of an old classification (design row 30) --------------------------------------------------


class Raising:
    """A classifier whose model call commits the switch (unless `switch` is None) and then raises `error`."""

    def __init__(self, error: Exception, switch: Callable[[], Any] | None) -> None:
        self.error, self.switch = error, switch

    def run(self, inp: ClassifierInput) -> ClassificationResult:
        if self.switch is not None:
            self.switch()
        raise self.error


def _invalid() -> InvalidOutput:
    return InvalidOutput([], repair_attempts=2, input_tokens=1, output_tokens=1, input_sha256="0" * 64)


@pytest.mark.parametrize(
    ("error", "max_attempts"),
    [
        (_invalid(), 3),  # InvalidOutput
        (LlmUnavailable("overloaded"), 1),  # retries exhausted
        (ValueError("a 400 the provider will not accept"), 3),  # any non-retryable error
    ],
    ids=["invalid-output", "retries-exhausted", "non-retryable"],
)
def test_a_terminal_failure_after_the_switch_requeues_the_job_for_the_current_transcript(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, error: Exception, max_attempts: int
) -> None:
    case = queue_tag(session, tag_settings)
    session.get_one(Job, case.job.id).max_attempts = max_attempts
    session.commit()
    switched: list[Transcript | None] = []
    failing = Raising(error, lambda: switched.append(_switch(factory(), case, tag_settings)))
    assert _run(factory, failing, tag_settings)  # type: ignore[arg-type]
    (new,) = switched
    assert new is not None
    (job,) = _tag_jobs(session, case.recording)
    assert (job.status, job.transcript_id, job.attempts, job.error_code, job.last_error) == (
        "queued",
        new.id,
        0,
        None,
        None,
    )
    assert _pending(session, case.recording) == []

    assert _run(factory, _classifier(session), tag_settings)
    _assert_tagged_once(session, case, new)


def test_a_terminal_failure_without_a_switch_still_fails_the_job(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    assert _run(factory, Raising(_invalid(), None), tag_settings)  # type: ignore[arg-type]
    (job,) = _tag_jobs(session, case.recording)
    assert (job.status, job.error_code, job.transcript_id) == ("failed", "invalid_output", case.transcript.id)


# --- the text is read under the recording's share lock (design rows 30 and 32) ----------------------------------------


class Recorded:
    """A classifier that remembers the text it was given."""

    def __init__(self, inner: Classifier) -> None:
        self.inner, self.texts = inner, list[str]()

    def run(self, inp: ClassifierInput) -> ClassificationResult:
        self.texts.append(inp.transcript_text)
        return self.inner.run(inp)


def _start_worker_behind_lock(
    session: Session, factory: sessionmaker[Session], settings: Settings, case: TagCase, classifier: Recorded
) -> tuple[Session, threading.Thread, list[bool]]:
    """The re-transcription is mid-switch: it holds the recording row `FOR UPDATE`. The tag job starts and its load
    waits for the share lock (seen in `pg_locks`). Returns the holder session, the worker thread and its outcome."""
    holder = factory()
    holder.scalar(select(Recording.id).where(Recording.id == case.recording.id).with_for_update())
    outcome = list[bool]()
    worker = threading.Thread(
        target=lambda: outcome.append(_run(factory, classifier, settings)),  # type: ignore[arg-type]
        daemon=True,
    )
    worker.start()
    wait_for_lock_wait(cast(Engine, session.get_bind()))
    return holder, worker, outcome


def test_a_switch_that_rolls_back_leaves_the_old_text_classified_for_the_old_transcript(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings, text="old words")
    recorded = Recorded(_classifier(session))
    holder, worker, outcome = _start_worker_behind_lock(session, factory, tag_settings, case, recorded)
    # the switch wrote the new sidecar over the live one and has not committed; then it fails and restores the old one
    assert case.transcript.json_path is not None
    live = Path(case.transcript.json_path)
    write_transcript_json(live.parent, live.stem, "new words")
    write_transcript_json(live.parent, live.stem, "old words")
    holder.rollback()
    worker.join(JOIN_TIMEOUT_S)
    holder.close()
    assert not worker.is_alive()
    assert outcome == [True]
    assert recorded.texts == ["old words"]
    (s,) = _pending(session, case.recording)
    assert s.transcript_id == case.transcript.id


def test_a_switch_that_commits_never_lets_the_old_transcript_be_classified_on_new_text(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings, text="old words")
    recorded = Recorded(_classifier(session))
    holder, worker, outcome = _start_worker_behind_lock(session, factory, tag_settings, case, recorded)
    new = _switch(holder, case, tag_settings)  # commits: the job named version 2, which is now superseded
    holder.close()
    worker.join(JOIN_TIMEOUT_S)
    assert not worker.is_alive()
    assert outcome == [True]
    assert new is not None
    assert recorded.texts == ["version three text"]  # the new transcript's text, tagged as the new transcript
    (s,) = _pending(session, case.recording)
    assert s.transcript_id == new.id


def test_the_text_captured_in_load_is_classified_even_if_the_live_file_changes_afterwards(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The race order: `_load` returns (lock released), then the switch writes the new live sidecar before its commit
    and fails, restoring the old file. The classification must be of the text `_load` captured."""
    case = queue_tag(session, tag_settings, text="old words")
    assert case.transcript.json_path is not None
    live = Path(case.transcript.json_path)
    real_load = tag_module._load  # noqa: SLF001 -- the seam between load and classification

    def load_then_switch_writes(*args: Any) -> Any:
        work = real_load(*args)
        write_transcript_json(live.parent, live.stem, "new words")  # the switch's file write, not yet committed
        return work

    monkeypatch.setattr(tag_module, "_load", load_then_switch_writes)
    recorded = Recorded(_classifier(session))
    assert _run(factory, recorded, tag_settings)  # type: ignore[arg-type]
    write_transcript_json(live.parent, live.stem, "old words")  # the switch rolled back and restored the file
    assert recorded.texts == ["old words"]
    (s,) = _pending(session, case.recording)
    assert s.transcript_id == case.transcript.id
