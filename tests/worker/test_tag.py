# SPDX-License-Identifier: AGPL-3.0-or-later
"""The tag job (tasks 7.6 and 7.8) over a scripted chat model, or the real chat model over a mock HTTP transport.

Nothing here reaches the Claude API: `tests/worker/conftest.py` removes the credentials and points the SDK at a host
that does not resolve.
"""

import json
import time
import traceback
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from db_helpers import (
    assign,
    make_job,
    make_pending_suggestion,
    make_recording,
    make_suggestion,
    make_transcript,
    seed_category,
)
from langchain_anthropic import ChatAnthropic
from pydantic import SecretStr
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DataError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from tag_helpers import (
    TEXT,
    TagCase,
    anthropic_answer,
    anthropic_error,
    category_key,
    make_classifier,
    queue_tag,
    serve_offline,
    write_transcript_json,
)
from tagging.fake_llm import Reply, ScriptedChatModel, auth_rejected, classification, rate_limited, server_error

from voiceintake import metrics, telemetry, transcript_files
from voiceintake.config import Settings
from voiceintake.db.enums import Bucket, JobKind, JobStatus, SuggestionStatus, TranscriptStatus
from voiceintake.db.models import Category, ClassifierVersion, Job, Recording, TagSuggestion, Transcript
from voiceintake.tagging.errors import LlmUnavailable
from voiceintake.tagging.graph import Classifier
from voiceintake.tagging.prompt import input_sha256, render_messages, transcript_text
from voiceintake.worker import tag as tag_module
from voiceintake.worker.tag import PendingGauge, create_chat_model, create_classifier, process_one_tag

PRIVATE_PHRASE = "secret plan for the weekend"  # a phrase of TEXT that must never reach telemetry
NEW_CATEGORY = {
    "name": "Home Renovation",
    "kind": "project",
    "description": "Work on the house.",
    "rationale": "No fit.",
}
UNKNOWN_KEY = classification("C9", 0.9)


@pytest.fixture
def factory(session: Session) -> sessionmaker[Session]:
    return sessionmaker(session.get_bind(), expire_on_commit=False)


@pytest.fixture
def tag_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"ANTHROPIC_API_KEY": SecretStr("test-key")})


def run(factory: sessionmaker[Session], classifier: Classifier, settings: Settings) -> bool:
    return process_one_tag(factory, classifier, settings, transcripts_dir=Path(settings.TRANSCRIPTS_DIR))


def job_of(factory: sessionmaker[Session], case: TagCase) -> Job:
    with factory() as s:
        return s.get_one(Job, case.job.id)


def suggestions(factory: sessionmaker[Session]) -> list[TagSuggestion]:
    with factory() as s:
        return list(s.scalars(select(TagSuggestion).order_by(TagSuggestion.id)))


def before_each_call(llm: ScriptedChatModel, monkeypatch: pytest.MonkeyPatch, hook: Callable[[], None]) -> None:
    answer = llm._answer  # noqa: SLF001 -- wrap the double so the test can act while the "model" is thinking

    def hooked(schema: Any, messages: Any) -> dict[str, Any]:
        hook()
        return answer(schema, messages)

    monkeypatch.setattr(llm, "_answer", hooked)


def touch_job(factory: sessionmaker[Session], case: TagCase, **values: object) -> None:
    """Change the job row from another session, as the reaper or a user would. A lock held by the worker's own
    transaction would make this fail after a second: no transaction may be open while the model runs."""
    with factory() as s:
        s.execute(text("SET LOCAL lock_timeout = '1s'"))
        s.execute(update(Job).where(Job.id == case.job.id).values(**values))
        s.commit()


def token_counts(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """What the worker adds to `vi.tagging.tokens`: `(count, attributes)` per direction."""
    added: list[tuple[Any, ...]] = []
    monkeypatch.setattr(metrics.tagging_tokens, "add", lambda *args, **kw: added.append(args))
    return added


def failures(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    added: list[tuple[Any, ...]] = []
    monkeypatch.setattr(metrics.jobs_failed, "add", lambda *args, **kw: added.append(args))
    return added


# --------------------------------------------------------------------------- what is stored


def test_confident_match_is_stored(session: Session, factory: sessionmaker[Session], tag_settings: Settings) -> None:
    case = queue_tag(session, tag_settings)
    journal, article = category_key(session, "Journal"), category_key(session, "Article")
    classifier, llm = make_classifier(
        [Reply(classification(journal, 0.91, alternatives=[(article, 0.4)], rationale="A diary entry."), 120, 30)]
    )
    assert run(factory, classifier, tag_settings)
    assert len(llm.calls) == 1
    with factory() as s:
        suggestion = s.scalars(select(TagSuggestion)).one()
        journal_row, article_row = seed_category(s, "Journal"), seed_category(s, "Article")
        assert suggestion.transcript_id == case.transcript.id
        assert (suggestion.best_category_id, suggestion.best_category_version) == (journal_row.id, 1)
        assert (suggestion.confidence, suggestion.bucket, suggestion.status) == (0.91, "high", "pending")
        assert suggestion.alternatives == [
            {"category_id": str(article_row.id), "category_version": 1, "confidence": 0.4}
        ]
        assert s.scalar(text("SELECT proposed_category IS NULL FROM tag_suggestions")) is True  # SQL NULL, not 'null'
        assert suggestion.rationale == "A diary entry."
        assert (suggestion.input_tokens, suggestion.output_tokens) == (120, 30)
        assert (suggestion.repair_attempts, suggestion.validation_log) == (0, [])
        assert suggestion.input_sha256 is not None and len(suggestion.input_sha256) == 64
        version = s.get_one(ClassifierVersion, suggestion.classifier_version_id)
        assert (version.provider, version.model, version.n_chars) == ("anthropic", "claude-haiku-5-5", 2000)
        assert [c["name"] for c in version.category_snapshot] == [
            c.name for c in sorted(s.scalars(select(Category)), key=lambda c: str(c.id))
        ]
        job = s.get_one(Job, case.job.id)
        assert (job.status, job.attempts, job.error_code, job.lease_until) == ("done", 1, None, None)


def test_the_stored_category_version_is_the_one_in_the_prompt(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    session.execute(update(Category).where(Category.name == "Journal").values(version=3, description="Newer text."))
    session.commit()
    classifier, llm = make_classifier([classification(category_key(session, "Journal"), 0.9)])
    assert run(factory, classifier, tag_settings)
    assert "Newer text." in llm.calls[0][0].text
    (suggestion,) = suggestions(factory)
    assert suggestion.best_category_version == 3
    assert job_of(factory, case).status == "done"


def test_weak_fit_goes_to_bucket_low(session: Session, factory: sessionmaker[Session], tag_settings: Settings) -> None:
    queue_tag(session, tag_settings)
    classifier, _ = make_classifier([classification(category_key(session, "Article"), 0.30)])
    assert run(factory, classifier, tag_settings)
    (suggestion,) = suggestions(factory)
    assert (suggestion.confidence, suggestion.bucket) == (0.30, "low")


def test_new_category_proposal_is_stored_and_the_registry_is_unchanged(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    queue_tag(session, tag_settings)
    key = category_key(session, "VoiceIntake")
    classifier, _ = make_classifier([classification(key, 0.55, new_category=NEW_CATEGORY)])
    assert run(factory, classifier, tag_settings)
    with factory() as s:
        suggestion = s.scalars(select(TagSuggestion)).one()
        assert suggestion.bucket == "new"
        assert suggestion.proposed_category == NEW_CATEGORY
        assert suggestion.best_category_id == seed_category(s, "VoiceIntake").id
        assert s.scalar(select(func.count()).select_from(Category)) == 3
        assert s.scalar(text("SELECT count(*) FROM category_versions")) == 3


def test_unknown_key_is_repaired_and_logged(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    queue_tag(session, tag_settings)
    classifier, llm = make_classifier([UNKNOWN_KEY, classification(category_key(session, "Journal"), 0.9)])
    assert run(factory, classifier, tag_settings)
    assert len(llm.calls) == 2
    (suggestion,) = suggestions(factory)
    assert suggestion.repair_attempts == 1
    log = suggestion.validation_log or []
    assert [entry["attempt"] for entry in log] == [0]
    assert log[0]["errors"][0]["code"] == "unknown_key"


def test_rate_limited_then_success(session: Session, factory: sessionmaker[Session], tag_settings: Settings) -> None:
    case = queue_tag(session, tag_settings)
    classifier, llm = make_classifier([rate_limited(), classification(category_key(session, "Journal"), 0.9)])
    assert run(factory, classifier, tag_settings)
    assert len(llm.calls) == 2
    (suggestion,) = suggestions(factory)
    assert suggestion.repair_attempts == 0
    assert job_of(factory, case).status == "done"


def test_supersede_on_store_leaves_reviewed_suggestions_alone(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    journal = seed_category(session, "Journal")
    old_pending = make_suggestion(session, case.transcript, SuggestionStatus.pending, category=journal)
    reviewed = make_suggestion(session, case.transcript, SuggestionStatus.reviewed, category=journal)
    other = make_pending_suggestion(session, journal)  # another transcript's pending suggestion
    session.commit()
    classifier, _ = make_classifier([classification(category_key(session, "Article"), 0.9)])
    assert run(factory, classifier, tag_settings)
    with factory() as s:
        statuses = {x.id: x.status for x in s.scalars(select(TagSuggestion))}
        assert statuses[old_pending.id] == "superseded"
        assert statuses[reviewed.id] == "reviewed"
        assert statuses[other.id] == "pending"
        new = [x for x in s.scalars(select(TagSuggestion)) if x.id not in {old_pending.id, reviewed.id, other.id}]
        assert [(x.transcript_id, x.status) for x in new] == [(case.transcript.id, "pending")]


def test_a_reviewed_recording_keeps_its_assignment(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    journal = seed_category(session, "Journal")
    accepted = make_suggestion(session, case.transcript, SuggestionStatus.reviewed, category=journal)
    review = assign(session, case.recording, accepted, journal)
    session.commit()
    classifier, _ = make_classifier([classification(category_key(session, "Article"), 0.9)])
    assert run(factory, classifier, tag_settings)
    with factory() as s:
        recording = s.get_one(Recording, case.recording.id)
        assert (recording.category_id, recording.assigned_review_id) == (journal.id, review.id)
        pending = s.scalars(select(TagSuggestion).where(TagSuggestion.status == "pending")).one()
        assert pending.best_category_id == seed_category(s, "Article").id


def test_the_job_without_a_transcript_id_tags_the_done_transcript(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    touch_job(factory, case, transcript_id=None)
    classifier, _ = make_classifier([classification(category_key(session, "Journal"), 0.9)])
    assert run(factory, classifier, tag_settings)
    (suggestion,) = suggestions(factory)
    assert suggestion.transcript_id == case.transcript.id


def test_nothing_to_do_and_only_tag_jobs_are_claimed(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    classifier, llm = make_classifier([])
    assert not run(factory, classifier, tag_settings)
    transcribe = make_job(session, make_recording(session), JobKind.transcribe, JobStatus.queued)
    session.commit()
    assert not run(factory, classifier, tag_settings)
    with factory() as s:
        assert s.get_one(Job, transcribe.id).status == "queued"
    assert llm.calls == []


# --------------------------------------------------------------------------- the input hash


@pytest.mark.parametrize("folder", ["Thoughts", None])
def test_the_input_hash_can_be_rebuilt_from_the_stored_rows(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, folder: str | None
) -> None:
    long_text = " ".join(f"word{n}" for n in range(1000))  # more than TAG_N_CHARS characters
    case = queue_tag(session, tag_settings, text=long_text, source_folder=folder)
    classifier, llm = make_classifier([classification(category_key(session, "Journal"), 0.9)])
    assert run(factory, classifier, tag_settings)
    with factory() as s:
        suggestion = s.scalars(select(TagSuggestion)).one()
        version = s.get_one(ClassifierVersion, suggestion.classifier_version_id)
        recording = s.get_one(Recording, case.recording.id)
        transcript = s.get_one(Transcript, case.transcript.id)
        assert transcript.json_path is not None
        payload = json.loads(Path(transcript.json_path).read_text(encoding="utf-8"))
        rebuilt = render_messages(
            version.prompt_template,
            version.n_chars,
            version.category_snapshot,
            recording.source_folder,
            transcript_text(payload),
        )
        assert version.n_chars == 2000 and len(long_text) > 2000
        assert input_sha256(rebuilt) == suggestion.input_sha256
        assert suggestion.input_sha256 == input_sha256(llm.calls[0])
        everything = " ".join(str(getattr(suggestion, c.name)) for c in TagSuggestion.__table__.columns)
        assert "word1 " not in everything  # a hash and codes: no transcript text in the row


def test_the_stored_hash_is_that_of_the_first_call_not_a_repair(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    classifier, llm = make_classifier([UNKNOWN_KEY, classification(category_key(session, "Journal"), 0.9)])
    assert run(factory, classifier, tag_settings)
    first, repair = llm.calls
    with factory() as s:
        suggestion = s.scalars(select(TagSuggestion)).one()
        version = s.get_one(ClassifierVersion, suggestion.classifier_version_id)
        rebuilt = render_messages(version.prompt_template, version.n_chars, version.category_snapshot, "Thoughts", TEXT)
    assert suggestion.repair_attempts == 1
    assert suggestion.input_sha256 == input_sha256(first)
    assert suggestion.input_sha256 != input_sha256(repair)
    assert input_sha256(rebuilt) == suggestion.input_sha256
    assert case.recording.source_folder == "Thoughts"


# --------------------------------------------------------------------------- failures


def test_invalid_after_max_repairs_fails_the_job_and_keeps_the_old_suggestion(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = queue_tag(session, tag_settings)
    old = make_suggestion(
        session, case.transcript, SuggestionStatus.pending, category=seed_category(session, "Journal")
    )
    session.commit()
    added = failures(monkeypatch)
    classifier, llm = make_classifier([UNKNOWN_KEY, UNKNOWN_KEY, UNKNOWN_KEY, classification("C1", 0.9)])
    assert run(factory, classifier, tag_settings)
    assert len(llm.calls) == 3  # TAG_MAX_REPAIRS + 1
    job = job_of(factory, case)
    assert (job.status, job.error_code, job.attempts) == ("failed", "invalid_output", 1)
    log = json.loads(job.last_error or "")
    assert [entry["attempt"] for entry in log] == [0, 1, 2]
    assert all(entry["errors"][0]["code"] == "unknown_key" for entry in log)
    (only,) = suggestions(factory)
    assert (only.id, only.status) == (old.id, "pending")  # untouched
    assert added == [(1, {"kind": "tag", "error_code": "invalid_output"})]


def test_exhausted_transport_retries_requeue_the_job_with_backoff_then_fail_it(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = queue_tag(session, tag_settings)
    touch_job(factory, case, max_attempts=2)
    added = failures(monkeypatch)
    classifier, llm = make_classifier([rate_limited()] * 8)  # LLM_TRANSPORT_RETRIES + 1 calls per attempt
    assert run(factory, classifier, tag_settings)
    job = job_of(factory, case)
    assert (job.status, job.error_code, job.attempts) == ("queued", "llm_unavailable", 1)
    assert job.run_after > datetime.now(UTC) + timedelta(seconds=20)
    assert "RateLimitError" in (job.last_error or "")
    assert not run(factory, classifier, tag_settings)  # backing off: not claimable yet
    touch_job(factory, case, run_after=datetime.now(UTC))
    assert run(factory, classifier, tag_settings)
    job = job_of(factory, case)
    assert (job.status, job.error_code, job.attempts) == ("failed", "llm_unavailable", 2)
    assert len(llm.calls) == 8
    assert suggestions(factory) == []
    assert added == [(1, {"kind": "tag", "error_code": "llm_unavailable"})] * 2


def test_an_auth_error_fails_the_job_on_the_first_call(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = queue_tag(session, tag_settings)
    added = failures(monkeypatch)
    classifier, llm = make_classifier([auth_rejected(), classification("C1", 0.9)])
    assert run(factory, classifier, tag_settings)
    assert len(llm.calls) == 1
    job = job_of(factory, case)
    assert (job.status, job.error_code, job.attempts) == ("failed", "auth_error", 1)
    assert "x-api-key" not in (job.last_error or "")
    assert added == [(1, {"kind": "tag", "error_code": "auth_error"})]


def _tokens(settings: Settings, input_tokens: int, output_tokens: int) -> list[tuple[Any, ...]]:
    model = settings.LLM_MODEL
    return [
        (input_tokens, {"direction": "input", "llm.model": model}),
        (output_tokens, {"direction": "output", "llm.model": model}),
    ]


def test_tokens_of_completed_calls_are_counted_when_the_transport_then_gives_out(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first call was invalid and paid for; its repair call gets 529 until the retries run out."""
    case = queue_tag(session, tag_settings)
    counted = token_counts(monkeypatch)
    classifier, _ = make_classifier([Reply(UNKNOWN_KEY, 120, 30), *[server_error(529)] * 4])
    assert run(factory, classifier, tag_settings)
    assert job_of(factory, case).error_code == "llm_unavailable"
    assert counted == _tokens(tag_settings, 120, 30)


def test_tokens_of_completed_calls_are_counted_when_a_repair_call_is_rejected(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = queue_tag(session, tag_settings)
    counted = token_counts(monkeypatch)
    classifier, _ = make_classifier([Reply(UNKNOWN_KEY, 120, 30), auth_rejected()])
    assert run(factory, classifier, tag_settings)
    assert job_of(factory, case).error_code == "auth_error"
    assert counted == _tokens(tag_settings, 120, 30)


def test_a_failure_before_any_completed_call_counts_zero_tokens(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue_tag(session, tag_settings)
    counted = token_counts(monkeypatch)
    classifier, _ = make_classifier([rate_limited()] * 4)
    assert run(factory, classifier, tag_settings)
    assert counted == _tokens(tag_settings, 0, 0)


@pytest.mark.parametrize("key", [None, SecretStr(""), SecretStr("  ")], ids=["unset", "empty", "blank"])
def test_a_missing_api_key_fails_the_job_without_a_model_call(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, key: SecretStr | None
) -> None:
    case = queue_tag(session, tag_settings)
    classifier, llm = make_classifier([classification("C1", 0.9)])
    assert run(factory, classifier, tag_settings.model_copy(update={"ANTHROPIC_API_KEY": key}))
    assert llm.calls == []
    job = job_of(factory, case)
    assert (job.status, job.error_code, job.attempts) == ("failed", "auth_error", 1)
    assert "ANTHROPIC_API_KEY" in (job.last_error or "")


def test_another_provider_does_not_need_the_anthropic_key(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    classifier, llm = make_classifier([classification(category_key(session, "Journal"), 0.9)])
    other = tag_settings.model_copy(update={"ANTHROPIC_API_KEY": None, "LLM_PROVIDER": "other", "LLM_MODEL": "m-1"})
    assert run(factory, classifier, other)
    assert len(llm.calls) == 1
    with factory() as s:
        version = s.get_one(ClassifierVersion, s.scalars(select(TagSuggestion)).one().classifier_version_id)
        assert (version.provider, version.model) == ("other", "m-1")
    assert job_of(factory, case).status == "done"


def test_an_unexpected_provider_error_fails_the_job_without_its_message(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    class BadRequest(Exception):
        status_code = 400

    case = queue_tag(session, tag_settings)
    added = failures(monkeypatch)
    classifier, llm = make_classifier([BadRequest(f"rejected: {PRIVATE_PHRASE}"), classification("C1", 0.9)])
    assert run(factory, classifier, tag_settings)
    assert len(llm.calls) == 1  # not retried
    job = job_of(factory, case)
    assert (job.status, job.error_code, job.attempts) == ("failed", "invalid_output", 1)
    assert job.last_error == "the classifier failed: BadRequest (HTTP 400)"
    assert added == [(1, {"kind": "tag", "error_code": "invalid_output"})]


def test_no_active_category_fails_the_job_without_a_model_call(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    session.execute(update(Category).values(active=False))
    session.commit()
    classifier, llm = make_classifier([classification("C1", 0.9)])
    assert run(factory, classifier, tag_settings)
    assert llm.calls == []
    job = job_of(factory, case)
    assert (job.status, job.error_code) == ("failed", "invalid_output")
    assert "no active category" in (job.last_error or "")


# --------------------------------------------------------------------------- the transcript


def test_a_recording_that_is_discarded_is_skipped(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings, discarded_at=datetime.now(UTC))
    classifier, llm = make_classifier([classification("C1", 0.9)])
    assert run(factory, classifier, tag_settings)
    assert llm.calls == []
    assert suggestions(factory) == []
    job = job_of(factory, case)
    assert (job.status, job.error_code, job.lease_until) == ("done", None, None)


def test_a_recording_discarded_while_the_model_runs_gets_no_suggestion(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = queue_tag(session, tag_settings)
    classifier, llm = make_classifier([classification(category_key(session, "Journal"), 0.9)])

    def discard() -> None:
        with factory() as s:
            s.get_one(Recording, case.recording.id).discarded_at = datetime.now(UTC)
            s.commit()

    before_each_call(llm, monkeypatch, discard)
    assert run(factory, classifier, tag_settings)
    assert len(llm.calls) == 1
    assert suggestions(factory) == []
    assert job_of(factory, case).status == "done"


def test_a_transcript_that_is_not_done_fails_the_job(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    case.transcript.status = TranscriptStatus.superseded.value
    case.transcript.supersede_reason = "model switch: test"  # `ck_transcripts_supersede_reason`
    session.commit()
    classifier, llm = make_classifier([classification("C1", 0.9)])
    assert run(factory, classifier, tag_settings)
    assert llm.calls == []
    job = job_of(factory, case)
    assert (job.status, job.error_code) == ("failed", "io_error")
    assert "no done transcript" in (job.last_error or "")


def test_a_missing_transcript_file_fails_the_job_at_once(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    assert case.transcript.json_path is not None
    Path(case.transcript.json_path).unlink()
    classifier, llm = make_classifier([classification("C1", 0.9)])
    assert run(factory, classifier, tag_settings)
    assert llm.calls == []
    job = job_of(factory, case)
    assert (job.status, job.error_code, job.attempts) == ("failed", "io_error", 1)
    assert "missing" in (job.last_error or "")


def test_a_transcript_without_a_json_path_fails_the_job(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    case.transcript.json_path = None
    session.commit()
    classifier, llm = make_classifier([classification("C1", 0.9)])
    assert run(factory, classifier, tag_settings)
    assert llm.calls == []
    job = job_of(factory, case)
    assert (job.status, job.error_code) == ("failed", "io_error")
    assert "missing" in (job.last_error or "")


def test_a_transcript_path_outside_the_transcripts_folder_is_not_read(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, tmp_path: Path
) -> None:
    case = queue_tag(session, tag_settings)
    outside = write_transcript_json(tmp_path / "elsewhere", "x", "text that must not be read")
    case.transcript.json_path = str(outside)
    session.commit()
    classifier, llm = make_classifier([classification("C1", 0.9)])
    assert run(factory, classifier, tag_settings)
    assert llm.calls == []
    assert (job_of(factory, case).status, job_of(factory, case).error_code) == ("failed", "io_error")


@pytest.mark.parametrize("content", ["not json {", "[1, 2]", '{"segments": [1]}'], ids=["syntax", "list", "segment"])
def test_a_transcript_file_that_is_not_a_transcript_fails_the_job(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, content: str
) -> None:
    case = queue_tag(session, tag_settings)
    assert case.transcript.json_path is not None
    Path(case.transcript.json_path).write_text(content, encoding="utf-8")
    classifier, llm = make_classifier([classification("C1", 0.9)])
    assert run(factory, classifier, tag_settings)
    assert llm.calls == []
    job = job_of(factory, case)
    assert (job.status, job.error_code, job.attempts) == ("failed", "io_error", 1)
    assert "not a valid transcript" in (job.last_error or "")


def test_an_unreadable_transcript_file_is_retried(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Unreadable(Path):
        def read_text(self, *args: Any, **kwargs: Any) -> str:
            raise PermissionError("denied")

    case = queue_tag(session, tag_settings)
    monkeypatch.setattr(transcript_files, "inside", lambda root, raw: Unreadable("transcript.json"))
    classifier, llm = make_classifier([classification("C1", 0.9)])
    assert run(factory, classifier, tag_settings)
    assert llm.calls == []
    job = job_of(factory, case)
    assert (job.status, job.error_code, job.attempts) == ("queued", "io_error", 1)
    assert job.last_error == "the transcript JSON file is unreadable: PermissionError"


# --------------------------------------------------------------------------- a reaped claim


def test_a_reaped_claim_drops_the_result(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = queue_tag(session, tag_settings)
    classifier, llm = make_classifier([classification(category_key(session, "Journal"), 0.9)])
    added = failures(monkeypatch)
    # the reaper requeued the job and another worker claimed it again: the claim token changed
    before_each_call(llm, monkeypatch, lambda: touch_job(factory, case, claim_token=uuid.uuid4()))
    assert run(factory, classifier, tag_settings)
    assert suggestions(factory) == []
    job = job_of(factory, case)
    assert (job.status, job.error_code) == ("running", None)  # the other claim is not ours to touch
    assert added == []


def test_a_reaped_claim_drops_the_failure_too(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = queue_tag(session, tag_settings)
    classifier, llm = make_classifier([auth_rejected()])
    added = failures(monkeypatch)
    before_each_call(llm, monkeypatch, lambda: touch_job(factory, case, claim_token=uuid.uuid4()))
    assert run(factory, classifier, tag_settings)
    job = job_of(factory, case)
    assert (job.status, job.error_code) == ("running", None)
    assert added == []


# --------------------------------------------------------------------------- telemetry


def _collect() -> tuple[Path, list[dict[str, Any]]]:
    path = telemetry.jsonl_path()
    telemetry.shutdown_telemetry()
    assert path is not None
    return path, [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def otel(tmp_path: Path) -> Iterator[None]:
    telemetry.reset_telemetry_for_tests()
    telemetry.init_telemetry(
        "vi-worker",
        Settings(_env_file=None, LOGS_DIR=str(tmp_path / "logs"), OTEL_EXPORTER_OTLP_ENDPOINT=""),  # pyright: ignore[reportCallIssue]
    )
    yield
    telemetry.reset_telemetry_for_tests()


@pytest.mark.usefixtures("otel")
def test_job_span_metrics_and_no_transcript_text_in_telemetry(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    case = queue_tag(session, tag_settings)
    failing = queue_tag(session, tag_settings)
    classifier, _ = make_classifier(
        [Reply(classification(category_key(session, "Journal"), 0.9), 120, 30), UNKNOWN_KEY, UNKNOWN_KEY, UNKNOWN_KEY]
    )
    assert run(factory, classifier, tag_settings)
    assert run(factory, classifier, tag_settings)
    path, rows = _collect()
    (suggestion,) = [s for s in suggestions(factory) if s.transcript_id == case.transcript.id]
    spans = [r for r in rows if r["kind"] == "span" and r["name"] == "tag.job"]
    ok, bad = (next(s for s in spans if s["attributes"]["vi.job_id"] == c.job.id) for c in (case, failing))
    assert ok["attributes"] == {
        "vi.job_id": case.job.id,
        "vi.recording_id": str(case.recording.id),
        "vi.transcript_id": str(case.transcript.id),
        "llm.model": "claude-haiku-5-5",
        "vi.classifier_version": str(suggestion.classifier_version_id),
    }
    assert ok["status"]["code"] == "UNSET"
    assert suggestion.trace_id == ok["trace_id"]
    assert bad["status"]["code"] == "ERROR"
    assert bad["attributes"]["vi.error_code"] == "invalid_output"
    assert "vi.classifier_version" not in bad["attributes"]
    validates = [r for r in rows if r["kind"] == "span" and r["name"] == "tagging.validate"]
    assert {v["trace_id"] for v in validates} == {ok["trace_id"], bad["trace_id"]}
    with factory() as s:
        assert s.get_one(Job, case.job.id).trace_id == ok["trace_id"]
    # force_flush and shutdown each export: keep the last (cumulative) point of every series
    series = {(r["name"], tuple(sorted(r["attributes"].items()))): r for r in rows if r["kind"] == "metric"}
    latency = series[("vi.tagging.latency_ms", (("llm.model", "claude-haiku-5-5"),))]
    assert latency["count"] == 1
    # the first job's 120 + 30, and the failed one's three attempts (3 x 100 input, 3 x 20 output tokens)
    tokens = {
        dict(key)["direction"]: row["value"] for (name, key), row in series.items() if name == "vi.tagging.tokens"
    }
    assert tokens == {"input": 120 + 300, "output": 30 + 60}
    failed = series[("vi.jobs.failed", (("error_code", "invalid_output"), ("kind", "tag")))]
    assert failed["value"] == 1
    assert PRIVATE_PHRASE not in path.read_text(encoding="utf-8")  # spans, metrics and logs of this process


@pytest.mark.usefixtures("otel")
def test_a_store_error_leaks_no_bound_parameters_into_logs_spans_or_the_raised_error(
    session: Session,
    factory: sessionmaker[Session],
    tag_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    marker = "SECRET-RATIONALE"
    case = queue_tag(session, tag_settings)
    classifier, _ = make_classifier([Reply(classification(category_key(session, "Journal"), 0.9), 120, 30)])

    def broken_store(*_args: object, **_kwargs: object) -> None:
        # str() of a SQLAlchemy error carries the statement and its bound parameters
        raise DataError(
            "INSERT INTO tag_suggestions ...", {"rationale": marker, "validation_log": marker}, Exception("x")
        )

    monkeypatch.setattr(tag_module, "_store", broken_store)
    with caplog.at_level("DEBUG"), pytest.raises(RuntimeError) as raised:
        run(factory, classifier, tag_settings)
    path, rows = _collect()
    error = raised.value
    assert str(error) == f"tag job {case.job.id} failed: DataError"
    assert error.__cause__ is None
    assert error.__context__ is None
    assert marker not in "".join(traceback.format_exception(error))
    assert marker not in caplog.text
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
        f"tag job {case.job.id} failed unexpectedly: DataError"
    ]
    (span,) = (r for r in rows if r["kind"] == "span" and r["name"] == "tag.job")
    assert span["status"]["code"] == "ERROR"
    assert span["status"]["description"] == "DataError"
    assert not span.get("events")
    assert marker not in path.read_text(encoding="utf-8")  # every span (SQL ones too), metric and log line


@pytest.mark.usefixtures("otel")
def test_a_known_failure_leaks_no_provider_text_into_logs_or_spans(
    session: Session,
    factory: sessionmaker[Session],
    tag_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    marker = "SECRET-PROVIDER-ECHO"
    case = queue_tag(session, tag_settings)

    class Unavailable:
        def run(self, _inp: object) -> object:
            try:
                raise ConnectionError(f"echoed request: {marker}")
            except ConnectionError as cause:
                raise LlmUnavailable(f"LLM unavailable: {marker}") from cause

    with caplog.at_level("DEBUG"):
        assert run(factory, Unavailable(), tag_settings)  # pyright: ignore[reportArgumentType]
    path, rows = _collect()
    assert job_of(factory, case).error_code == "llm_unavailable"
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert [r.getMessage() for r in warnings] == [f"tag job {case.job.id} failed: llm_unavailable: LlmUnavailable"]
    assert all(r.exc_info is None and not r.exc_text for r in caplog.records)
    assert marker not in caplog.text
    (span,) = (r for r in rows if r["kind"] == "span" and r["name"] == "tag.job")
    assert span["status"]["code"] == "ERROR"
    assert span["status"]["description"] == "llm_unavailable: LlmUnavailable"
    assert span["attributes"]["vi.error_code"] == "llm_unavailable"
    assert not span.get("events")  # no recorded exception, so no stack trace with the chained cause
    assert marker not in path.read_text(encoding="utf-8")


@pytest.mark.usefixtures("otel")
def test_langchain_spans_nest_under_the_job_and_carry_no_transcript_text(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "LANGSMITH_TRACING_V2", "false"
    )  # as deploy/compose.yaml sets it: these spans do not need LangSmith
    telemetry.instrument_langchain()  # as the worker's main does, before any chat model is built
    quiet, loud = queue_tag(session, tag_settings), queue_tag(session, tag_settings)
    answers = iter([UNKNOWN_KEY, classification("C1", 0.9), classification("C1", 0.9)])

    def handler(request: httpx2.Request) -> httpx2.Response:
        return anthropic_answer(next(answers))

    classifier = _offline_classifier(monkeypatch, tag_settings, handler)
    assert run(factory, classifier, tag_settings)  # one repair: two model calls
    monkeypatch.setenv("TRACELOOP_TRACE_CONTENT", "true")  # control: the switch is what keeps the content out
    assert run(factory, classifier, tag_settings)
    path, rows = _collect()
    spans = [r for r in rows if r["kind"] == "span"]
    by_trace: dict[str, list[dict[str, Any]]] = {}
    for span in spans:
        by_trace.setdefault(span["trace_id"], []).append(span)
    traces = {
        next(s for s in members if s["name"] == "tag.job")["attributes"]["vi.job_id"]: members
        for members in by_trace.values()
    }
    first, second = traces[quiet.job.id], traces[loud.job.id]
    names = {s["name"] for s in first}
    # graph, node and model-call spans (OpenLLMetry) and the classifier's own spans
    assert {"invoke_agent LangGraph", "ChatAnthropic.chat"} <= names
    assert {"tagging.validate", "tagging.repair", "execute_task classify"} <= names
    assert sum(1 for s in first if s["name"] == "ChatAnthropic.chat") == 2
    by_id = {s["span_id"]: s for s in first}

    def under_the_job(span: dict[str, Any]) -> bool:
        while span["parent_span_id"] is not None:
            span = by_id[span["parent_span_id"]]
            if span["name"] == "tag.job":
                return True
        return False

    assert all(under_the_job(s) for s in first if s["name"] != "tag.job")  # one tree per job
    assert PRIVATE_PHRASE not in json.dumps(first)
    assert PRIVATE_PHRASE in json.dumps(second)  # content capture on: the same run would have leaked it
    assert (job_of(factory, quiet).status, job_of(factory, loud).status) == ("done", "done")
    assert path.exists()


def test_the_pending_gauge_reaches_the_metrics_export(
    session: Session, factory: sessionmaker[Session], tmp_path: Path
) -> None:
    journal = seed_category(session, "Journal")
    for bucket, count in ((Bucket.high, 3), (Bucket.low, 2), (Bucket.new, 1)):
        for _ in range(count):
            make_pending_suggestion(session, journal, bucket=bucket)
    session.commit()
    telemetry.reset_telemetry_for_tests()
    telemetry.init_telemetry(
        "vi-worker",
        Settings(_env_file=None, LOGS_DIR=str(tmp_path / "logs"), OTEL_EXPORTER_OTLP_ENDPOINT=""),  # pyright: ignore[reportCallIssue]
        export_interval_s=0.2,  # what the worker does with METRICS_GAUGE_S
    )
    try:
        metrics.register_review_pending_gauge(PendingGauge(factory))
        path = telemetry.jsonl_path()
        assert path is not None
        seen: dict[str, float] = {}
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and len(seen) < 3:  # periodic export: no shutdown, no flush
            time.sleep(0.1)
            if path.exists():
                rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
                seen = {
                    r["attributes"]["bucket"]: r["value"]
                    for r in rows
                    if r["kind"] == "metric" and r["name"] == "vi.review.pending"
                }
        assert seen == {"high": 3, "low": 2, "new": 1}
    finally:
        telemetry.reset_telemetry_for_tests()
        metrics._gauge_callback = None  # pyright: ignore[reportPrivateUsage]


# --------------------------------------------------------------------------- the pending gauge


def test_pending_gauge_counts_every_bucket_and_only_pending(session: Session, factory: sessionmaker[Session]) -> None:
    journal = seed_category(session, "Journal")
    assert PendingGauge(factory)() == {"high": 0, "low": 0, "new": 0}
    for bucket, count in ((Bucket.high, 3), (Bucket.low, 2), (Bucket.new, 1)):
        for _ in range(count):
            make_pending_suggestion(session, journal, bucket=bucket)
    transcript = make_transcript(session, make_recording(session), TranscriptStatus.done)
    make_suggestion(session, transcript, SuggestionStatus.reviewed, category=journal, bucket=Bucket.high)
    make_suggestion(session, transcript, SuggestionStatus.superseded, category=journal, bucket=Bucket.low)
    session.commit()
    assert PendingGauge(factory)() == {"high": 3, "low": 2, "new": 1}


def test_pending_gauge_reports_the_last_counts_when_the_database_fails(
    session: Session, factory: sessionmaker[Session], caplog: pytest.LogCaptureFixture
) -> None:
    make_pending_suggestion(session, seed_category(session, "Journal"), bucket=Bucket.low)
    session.commit()
    broken = False

    def flaky() -> Session:
        if broken:
            raise OperationalError("select", {}, Exception("connection refused"))
        return factory()

    gauge = PendingGauge(flaky)
    assert gauge() == {"high": 0, "low": 1, "new": 0}
    broken = True
    with caplog.at_level("WARNING", logger="voiceintake.worker.tag"):
        assert gauge() == {"high": 0, "low": 1, "new": 0}
    assert "vi.review.pending" in caplog.text
    assert PendingGauge(flaky)() == {"high": 0, "low": 0, "new": 0}  # nothing seen yet: zeros, and no raise


# --------------------------------------------------------------------------- the chat model


@pytest.mark.parametrize("model", ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-4-8", "claude-haiku-4-5"])
def test_the_chat_model_for_a_claude_model(tag_settings: Settings, model: str) -> None:
    chat = create_chat_model(tag_settings.model_copy(update={"LLM_MODEL": model}))
    assert isinstance(chat, ChatAnthropic)
    # the model's default effort: nothing is sent for it (design row 56)
    assert (chat.model, chat.max_tokens, chat.max_retries, chat.reasoning_effort) == (model, 4096, 0, None)
    assert chat.anthropic_api_key.get_secret_value() == "test-key"


def test_another_provider_gets_no_anthropic_options(tag_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    chat: Any = object()

    def fake_init(model: str, **kwargs: Any) -> Any:
        seen.update(model=model, **kwargs)
        return chat

    monkeypatch.setattr(tag_module, "init_chat_model", fake_init)
    settings = tag_settings.model_copy(update={"LLM_PROVIDER": "openai", "LLM_MODEL": "gpt-x"})
    assert create_chat_model(settings) is chat
    assert seen == {"model": "gpt-x", "model_provider": "openai", "max_retries": 0, "max_tokens": 4096}


def _offline_classifier(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, handler: Callable[[httpx2.Request], httpx2.Response]
) -> Classifier:
    """`create_classifier` with the chat model it builds served by `handler` instead of the network."""

    def build(s: Settings) -> Any:
        chat = create_chat_model(s)
        serve_offline(chat, handler)
        return chat

    monkeypatch.setattr(tag_module, "create_chat_model", build)
    return create_classifier(settings)


def test_the_real_chat_model_sends_the_expected_request_and_the_job_stores_the_answer(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = queue_tag(session, tag_settings)
    requests: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(json.loads(request.content))
        return anthropic_answer(classification("C2", 0.7))

    assert run(factory, _offline_classifier(monkeypatch, tag_settings, handler), tag_settings)
    (body,) = requests
    assert (body["model"], body["max_tokens"]) == ("claude-haiku-5-5", 4096)
    assert "effort" not in body["output_config"]  # the model's default effort (design row 56)
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "thinking" not in body and "temperature" not in body and "tool_choice" not in body
    assert "C1: " in json.dumps(body["system"]) and PRIVATE_PHRASE in json.dumps(body["messages"])
    (suggestion,) = suggestions(factory)
    assert (suggestion.confidence, suggestion.bucket, suggestion.input_tokens, suggestion.output_tokens) == (
        0.7,
        "low",
        50,
        10,
    )
    assert job_of(factory, case).status == "done"


def test_the_classifier_follows_the_repair_setting(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = queue_tag(session, tag_settings)
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return anthropic_answer(UNKNOWN_KEY)

    classifier = _offline_classifier(monkeypatch, tag_settings.model_copy(update={"TAG_MAX_REPAIRS": 1}), handler)
    assert run(factory, classifier, tag_settings)
    assert len(requests) == 2
    job = job_of(factory, case)
    assert (job.status, job.error_code) == ("failed", "invalid_output")
    assert len(json.loads(job.last_error or "")) == 2


def test_a_401_from_the_real_client_is_one_request_and_an_auth_error(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = queue_tag(session, tag_settings)
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return anthropic_error(401, "authentication_error")

    assert run(factory, _offline_classifier(monkeypatch, tag_settings, handler), tag_settings)
    assert len(requests) == 1
    assert (job_of(factory, case).status, job_of(factory, case).error_code) == ("failed", "auth_error")
