# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lock order between the tag worker and the review API (design D12): the recording first, then the suggestion.

The worker's store takes a share lock on the recording and then updates the transcript's pending suggestion; a review
decision locks a recording and a suggestion too. If one took them in the opposite order, a re-tag finishing while the
reviewer decides could deadlock. Both tests watch the SQL: one asserts the order of the locking statements, the other
makes the two sides overlap, which deadlocks (and one of them fails) with any other order.
"""

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from db_helpers import make_suggestion, seed_category
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from tag_helpers import category_key, make_classifier, queue_tag
from tagging.fake_llm import classification

from voiceintake.api.app import create_app
from voiceintake.config import Settings
from voiceintake.db.enums import Bucket, SuggestionStatus
from voiceintake.db.models import TagSuggestion
from voiceintake.telemetry import reset_telemetry_for_tests
from voiceintake.worker.tag import process_one_tag

# How long an actor that holds its first lock waits for the other one to hold its own. They meet at once when the lock
# orders differ (and then deadlock); with one common order the second actor is blocked behind the first, so the wait
# runs out.
BARRIER_TIMEOUT_S = 2.0


def lock_taken(statement: str) -> str | None:
    """`recordings` or `tag_suggestions` when `statement` takes a lock on rows of that table, else None.

    The API's `SELECT ... FOR UPDATE`, the worker's `SELECT ... FOR SHARE` on the recording and its `UPDATE` of the
    suggestion are the only statements that do. (A category lock or the job lock are different tables.)
    """
    text = " ".join(statement.split())
    if text.startswith("UPDATE tag_suggestions"):
        return "tag_suggestions"
    if text.endswith(("FOR UPDATE", "FOR SHARE")):
        for table in ("recordings", "tag_suggestions"):
            if f"FROM {table} " in text:
                return table
    return None


@pytest.fixture
def app_client(settings: Settings, migrated_engine: Engine) -> Iterator[TestClient]:
    reset_telemetry_for_tests()
    with TestClient(create_app(settings)) as client:
        yield client
    reset_telemetry_for_tests()


@pytest.fixture
def factory(migrated_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(migrated_engine, expire_on_commit=False)


@pytest.fixture
def tag_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"ANTHROPIC_API_KEY": SecretStr("test-key")})


class Watch:
    """Records the order of locking statements per actor and, optionally, makes the actors meet after their first."""

    def __init__(self, meet: bool = False) -> None:
        self.meet = meet
        self.barrier = threading.Barrier(2)
        self.log: dict[str, list[str]] = {}
        self._lock = threading.Lock()

    def __call__(self, conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        table = lock_taken(statement)
        if table is None:
            return
        text = " ".join(statement.split())
        actor = "worker" if text.startswith("UPDATE") or text.endswith("FOR SHARE") else "api"
        with self._lock:
            first = actor not in self.log
            self.log.setdefault(actor, []).append(table)
        if self.meet and first:
            try:
                self.barrier.wait(BARRIER_TIMEOUT_S)
            except threading.BrokenBarrierError:
                pass  # the other actor waits for a lock this one holds: they cannot overlap in this order

    def __enter__(self) -> Watch:
        event.listen(Engine, "after_cursor_execute", self)
        return self

    def __exit__(self, *exc: object) -> None:
        event.remove(Engine, "after_cursor_execute", self)


def _setup(session: Session, settings: Settings) -> tuple[Any, TagSuggestion]:
    case = queue_tag(session, settings)
    old = make_suggestion(
        session,
        case.transcript,
        SuggestionStatus.pending,
        category=seed_category(session, "Journal"),
        bucket=Bucket.high,
        confidence=0.9,
    )
    session.commit()
    return case, old


def _decide(client: TestClient, old: TagSuggestion) -> Any:
    return client.post(f"/api/review/items/{old.id}/decision", json={"action": "accept", "expected_status": "pending"})


def _bulk(client: TestClient, old: TagSuggestion) -> Any:
    return client.post("/api/review/bulk-accept", json={"ids": [str(old.id)]})


API_CALLS: dict[str, Callable[[TestClient, TagSuggestion], Any]] = {"decision": _decide, "bulk-accept": _bulk}


def _run_worker(factory: sessionmaker[Session], settings: Settings, session: Session) -> bool:
    classifier, _ = make_classifier([classification(category_key(session, "Journal"), 0.9)])
    return process_one_tag(factory, classifier, settings, transcripts_dir=Path(settings.TRANSCRIPTS_DIR))


@pytest.mark.parametrize("call", API_CALLS)
def test_the_api_and_the_worker_lock_the_recording_before_the_suggestion(
    session: Session,
    factory: sessionmaker[Session],
    app_client: TestClient,
    tag_settings: Settings,
    call: str,
) -> None:
    _, old = _setup(session, tag_settings)
    with Watch() as watch:  # the reviewer's decision
        assert API_CALLS[call](app_client, old).status_code == 200
    assert watch.log["api"][0] == "recordings", watch.log
    assert watch.log["api"].index("recordings") < watch.log["api"].index("tag_suggestions"), watch.log

    with Watch() as watch:  # the re-tag finishing after the decision: it stores the new suggestion
        assert _run_worker(factory, tag_settings, session)
    # the load step reads the recording FOR SHARE in its own transaction; the store then locks recording, suggestion
    assert watch.log["worker"] == ["recordings", "recordings", "tag_suggestions"], watch.log


@pytest.mark.parametrize("call", API_CALLS)
def test_a_decision_and_a_re_tag_that_finishes_meanwhile_do_not_deadlock(
    session: Session,
    factory: sessionmaker[Session],
    app_client: TestClient,
    tag_settings: Settings,
    call: str,
) -> None:
    case, old = _setup(session, tag_settings)
    with Watch(meet=True) as watch, ThreadPoolExecutor(max_workers=2) as pool:
        api = pool.submit(API_CALLS[call], app_client, old)
        worker = pool.submit(_run_worker, factory, tag_settings, session)
        response = api.result(timeout=30)  # a deadlock fails one of the two (after Postgres's deadlock_timeout)
        assert worker.result(timeout=30) is True
    assert "recordings" in watch.log["api"] and "recordings" in watch.log["worker"]
    session.rollback()
    statuses = sorted(s.status for s in session.scalars(select(TagSuggestion)))
    if response.status_code == 200:  # the decision went first: the re-tag stores a second suggestion
        assert statuses == ["pending", "reviewed"]
    else:  # the re-tag went first: it superseded the item the reviewer was looking at
        assert response.status_code == 409, response.text
        assert statuses == ["pending", "superseded"]
    session.refresh(case.job)
    assert case.job.status == "done"


def test_the_worker_locks_the_recording_before_its_job_row(
    session: Session, factory: sessionmaker[Session], tag_settings: Settings
) -> None:
    # Copilot on PR 52: the load step locked (and updated) its job row and then waited for the recording, which a
    # re-transcription switch holds while it queues a tag job and so waits for that job row: a deadlock. Every writer
    # that queues a tag job holds the recording first, so in each worker transaction the recording comes first.
    _setup(session, tag_settings)
    events: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        text = " ".join(statement.split())
        if text.endswith("FOR SHARE") and "FROM recordings " in text:
            events.append("recording")
        elif text.startswith("UPDATE jobs") or (text.endswith("FOR UPDATE") and "FROM jobs " in text):
            events.append("job")

    def commit(conn: Any) -> None:
        events.append("commit")

    event.listen(Engine, "after_cursor_execute", record)
    event.listen(Engine, "commit", commit)
    try:
        assert _run_worker(factory, tag_settings, session)
    finally:
        event.remove(Engine, "after_cursor_execute", record)
        event.remove(Engine, "commit", commit)
    transactions = [t.split() for t in " ".join(events).split("commit")]
    locking = [t for t in transactions if "recording" in t]
    assert len(locking) == 2, events  # the load step and the store step
    for t in locking:
        assert t.index("recording") < t.index("job"), events
