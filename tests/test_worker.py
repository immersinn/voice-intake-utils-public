# SPDX-License-Identifier: AGPL-3.0-or-later
import signal
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from db_helpers import make_job, make_recording
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session
from tagging.fake_llm import ScriptedChatModel, classification

from voiceintake.config import Settings
from voiceintake.db.enums import JobKind, JobStatus
from voiceintake.db.models import Job, TagSuggestion
from voiceintake.stt.fake import FakeEngine
from voiceintake.tagging.graph import Classifier, build_classifier
from voiceintake.worker import __main__ as worker
from voiceintake.worker.tag import PendingGauge


@pytest.fixture(autouse=True)
def _no_real_claude_api(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:  # pyright: ignore[reportUnusedFunction]
    """No credentials, and an Anthropic client built by accident points at a host that does not resolve."""
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_URL"):
        monkeypatch.setenv(name, "http://anthropic.invalid")
    yield


def _run(settings: Settings, alive: Path, until, **kw: Any) -> None:  # noqa: ANN001
    stop = threading.Event()
    t = threading.Thread(
        target=worker.run_forever,
        args=(stop,),
        kwargs={
            "settings": settings,
            "alive_file": alive,
            "interval_s": 0.05,
            "engine_factory": lambda _s: FakeEngine(),
            "idle_s": 0.05,
            **kw,
        },
    )
    t.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not until():
        time.sleep(0.05)
    stop.set()
    t.join(5)
    assert not t.is_alive()


def test_loop_touches_alive_file_and_reaps(session: Session, settings: Settings, tmp_path: Path) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.tag, JobStatus.running)  # a tag job: the transcribe threads must not claim it
    job.lease_until = datetime.now(UTC) - timedelta(seconds=30)
    session.commit()
    alive = tmp_path / "alive"

    def reaped() -> bool:
        with Session(session.get_bind()) as s:
            return s.get_one(Job, job.id).status == "queued"

    _run(settings, alive, lambda: alive.exists() and reaped())
    assert alive.exists()
    assert reaped()


def test_loop_survives_reaper_errors(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[int] = []

    def boom(_session: Session) -> int:
        calls.append(1)
        raise RuntimeError("db down")

    monkeypatch.setattr(worker, "reap_expired", boom)
    alive = tmp_path / "alive"
    _run(settings, alive, lambda: len(calls) >= 2)
    assert alive.exists()
    assert "reaper failed" in caplog.text


def test_loop_exits_immediately_when_stopped(settings: Settings, tmp_path: Path) -> None:
    stop = threading.Event()
    stop.set()
    worker.run_forever(stop, settings=settings, alive_file=tmp_path / "alive", interval_s=0.01)
    assert not (tmp_path / "alive").exists()


def test_sigterm_handler_sets_stop() -> None:
    stop = threading.Event()
    previous_term, previous_int = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        worker.install_sigterm(stop)
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        handler(signal.SIGTERM, None)
        assert stop.is_set()
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)


def test_main_runs_until_stopped(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(stop: threading.Event, *, settings: Settings, alive_file: Path, classifier_factory: Any) -> None:
        seen.update(stop=stop, alive=alive_file, classifier_factory=classifier_factory)

    def fake_init(name: str, s: Settings, **kw: Any) -> None:
        seen.update(service=name, init=kw)

    monkeypatch.setattr(worker, "run_forever", fake_run)
    monkeypatch.setattr(worker, "install_sigterm", lambda stop: None)
    monkeypatch.setattr(worker, "init_telemetry", fake_init)
    monkeypatch.setattr(worker, "instrument_langchain", lambda: seen.update(langchain=True))
    monkeypatch.setattr(worker.metrics, "register_review_pending_gauge", lambda cb: seen.update(gauge=cb))
    monkeypatch.setattr(worker, "shutdown_telemetry", lambda: seen.update(shutdown=True))
    assert worker.main() == 0
    assert seen["alive"] == Path("/tmp/vi-worker-alive")  # noqa: S108 -- the documented healthcheck path
    assert (seen["service"], seen["shutdown"], seen["langchain"]) == ("vi-worker", True, True)
    assert seen["init"] == {"export_interval_s": settings.METRICS_GAUGE_S}  # the gauge is exported that often
    assert isinstance(seen["gauge"], PendingGauge)
    assert seen["classifier_factory"] is worker.create_classifier


def test_loop_with_nothing_to_reap(session: Session, settings: Settings, tmp_path: Path) -> None:
    alive = tmp_path / "alive"
    _run(settings, alive, alive.exists)
    assert alive.exists()


# --------------------------------------------------------------------------- the tag threads


def _scripted(calls: list[ScriptedChatModel] | None = None):  # noqa: ANN202
    def factory(_settings: Settings) -> Classifier:
        llm = ScriptedChatModel([classification("C1", 0.9)] * 10)
        if calls is not None:
            calls.append(llm)
        return build_classifier(
            llm, max_repairs=2, transport_retries=1, t_high=0.8, retry_initial_interval=0.01, retry_jitter=False
        )

    return factory


def _jobs(session: Session, kind: JobKind) -> list[Job]:
    with Session(session.get_bind()) as s:
        return list(s.scalars(select(Job).where(Job.kind == kind.value).order_by(Job.id)))


def test_a_transcribed_recording_is_tagged_by_the_tag_threads(
    session: Session, settings: Settings, tmp_path: Path
) -> None:
    rec = make_recording(session)
    make_job(session, rec, JobKind.transcribe, JobStatus.queued)
    session.commit()
    models: list[ScriptedChatModel] = []

    def tagged() -> bool:
        with Session(session.get_bind()) as s:
            return s.scalars(select(TagSuggestion)).first() is not None and len(models) == settings.TAG_CONCURRENCY

    keyed = settings.model_copy(update={"ANTHROPIC_API_KEY": SecretStr("test-key")})
    _run(keyed, tmp_path / "alive", tagged, classifier_factory=_scripted(models))
    with Session(session.get_bind()) as s:
        suggestion = s.scalars(select(TagSuggestion)).one()
        assert (suggestion.status, suggestion.bucket) == ("pending", "high")
    assert [j.status for j in _jobs(session, JobKind.transcribe)] == ["done"]
    assert [j.status for j in _jobs(session, JobKind.tag)] == ["done"]
    assert len(models) == settings.TAG_CONCURRENCY  # one classifier per tag thread
    assert sum(len(m.calls) for m in models) == 1


def test_tag_threads_start_only_with_a_classifier_factory(settings: Settings, tmp_path: Path) -> None:
    names: set[str] = set()

    def seen() -> bool:
        names.update(t.name for t in threading.enumerate())
        return any(n.startswith("transcribe-") for n in names)

    _run(settings, tmp_path / "alive", seen)
    assert not any(n.startswith("tag-") for n in names)
    names.clear()

    def seen_tag_threads() -> bool:  # the tag threads start after the transcribe one: wait for them, not for it
        names.update(t.name for t in threading.enumerate())
        return {"tag-0", "tag-1", "tag-2"} <= names

    tagged = settings.model_copy(update={"TAG_CONCURRENCY": 3})
    _run(tagged, tmp_path / "alive", seen_tag_threads, classifier_factory=_scripted())
    assert {n for n in names if n.startswith("tag-")} == {"tag-0", "tag-1", "tag-2"}


def test_a_classifier_that_cannot_be_built_does_not_stop_transcription(
    session: Session, settings: Settings, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rec = make_recording(session)
    job = make_job(session, rec, JobKind.transcribe, JobStatus.queued)
    session.commit()
    attempts: list[int] = []

    def broken(_settings: Settings) -> Classifier:
        attempts.append(1)
        raise RuntimeError("no such model provider")

    def done() -> bool:
        with Session(session.get_bind()) as s:
            return s.get_one(Job, job.id).status == "done" and len(attempts) >= 2

    _run(settings, tmp_path / "alive", done, classifier_factory=broken, engine_retry_s=0.05)
    assert len(attempts) >= 2  # retried, not given up
    assert "classifier could not be created" in caplog.text
    assert [j.status for j in _jobs(session, JobKind.tag)] == ["queued"]  # waiting, not failed


def test_a_missing_api_key_fails_tag_jobs_while_transcription_goes_on(
    session: Session, settings: Settings, tmp_path: Path
) -> None:
    for _ in range(2):
        make_job(session, make_recording(session), JobKind.transcribe, JobStatus.queued)
    session.commit()

    def settled() -> bool:
        tags = _jobs(session, JobKind.tag)
        return len(tags) == 2 and all(j.status == "failed" for j in tags)

    # the real classifier factory: with no key the chat model is built but never called
    _run(
        settings.model_copy(update={"ANTHROPIC_API_KEY": None}),
        tmp_path / "alive",
        settled,
        classifier_factory=worker.create_classifier,
    )
    assert [j.status for j in _jobs(session, JobKind.transcribe)] == ["done", "done"]
    tags = _jobs(session, JobKind.tag)
    assert [(j.status, j.error_code) for j in tags] == [("failed", "auth_error")] * 2


def test_an_error_in_the_tag_loop_is_logged_and_the_loop_goes_on(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[int] = []

    def boom(*args: Any, **kwargs: Any) -> bool:
        calls.append(1)
        raise RuntimeError("database went away")

    monkeypatch.setattr(worker, "process_one_tag", boom)
    _run(settings, tmp_path / "alive", lambda: len(calls) >= 3, classifier_factory=_scripted())
    assert len(calls) >= 3  # the thread survived the first error
    assert "tag loop error: RuntimeError" in caplog.text


def test_the_tag_loop_logs_the_error_type_only(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    marker = "SECRET-BOUND-PARAMETER"
    calls: list[int] = []

    def boom(*args: Any, **kwargs: Any) -> bool:
        calls.append(1)
        try:
            raise ValueError(f"cause {marker}")
        except ValueError as cause:
            raise RuntimeError(f"database error {marker}") from cause

    monkeypatch.setattr(worker, "process_one_tag", boom)
    _run(settings, tmp_path / "alive", lambda: len(calls) >= 1, classifier_factory=_scripted())
    records = [r for r in caplog.records if r.name == "voiceintake.worker" and "tag loop" in r.getMessage()]
    assert records
    assert all(r.getMessage() == "tag loop error: RuntimeError" for r in records)
    assert all(r.exc_info is None and not r.exc_text for r in records)
    assert marker not in caplog.text


def test_warn_about_fakes_names_each_fake(caplog: pytest.LogCaptureFixture) -> None:
    quiet = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    both = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        STT_ENGINE="fake",
        LLM_PROVIDER="fake",
        VI_ALLOW_FAKES=True,
        FAKE_FIXTURES="/secret/path.json",
    )
    with caplog.at_level("WARNING", logger="voiceintake.worker"):
        worker.warn_about_fakes(quiet)
        assert caplog.records == []
        worker.warn_about_fakes(both)
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert "STT_ENGINE=fake, LLM_PROVIDER=fake" in caplog.text
    assert "/secret/path.json" not in caplog.text
