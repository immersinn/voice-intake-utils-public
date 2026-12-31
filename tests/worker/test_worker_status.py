# SPDX-License-Identifier: AGPL-3.0-or-later
"""The worker's status row (design D9, rows 26 to 28; tasks 1.8 and 1.9)."""

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from db_helpers import make_job, make_recording
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from voiceintake.config import Settings
from voiceintake.db.enums import JobKind, JobStatus, SttState
from voiceintake.db.models import Job, WorkerStatus
from voiceintake.stt.engine import ModelMissingError, SttEngine
from voiceintake.stt.fake import FakeEngine
from voiceintake.worker import __main__ as worker
from voiceintake.worker.status import (
    WORKER_ROW_ID,
    WORKER_STALE_AFTER_S,
    WORKER_STATUS_INTERVAL_S,
    StatusReporter,
)

T0 = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def factory(session: Session) -> sessionmaker[Session]:
    return sessionmaker(session.get_bind(), expire_on_commit=False)


def _row(factory: sessionmaker[Session]) -> WorkerStatus | None:
    with factory() as s:
        return s.get(WorkerStatus, WORKER_ROW_ID)


def _count(factory: sessionmaker[Session]) -> int:
    with factory() as s:
        return s.scalar(select(func.count()).select_from(WorkerStatus)) or 0


def test_constants_are_the_planned_values() -> None:  # design row 28
    assert WORKER_STATUS_INTERVAL_S == 300
    assert WORKER_STALE_AFTER_S == 660


@pytest.mark.parametrize("state", list(SttState))
def test_each_state_is_written_with_the_identity(
    factory: sessionmaker[Session], settings: Settings, state: SttState
) -> None:
    clock = Clock()
    assert StatusReporter(factory, settings, clock=clock).tick(state)
    row = _row(factory)
    assert row is not None
    assert (row.stt_state, row.started_at, row.last_seen_at) == (state.value, T0, T0)
    assert (row.stt_model_name, row.stt_model_version) == (
        "FluidVoice-Labs/fluid-speech-pro-onnx",
        "rev:fa588e9f87f1b9ad",
    )


def test_the_fake_engine_is_ready_as_fake(factory: sessionmaker[Session], settings: Settings) -> None:
    fake = settings.model_copy(update={"STT_ENGINE": "fake", "VI_ALLOW_FAKES": True})
    StatusReporter(factory, fake, clock=Clock()).tick(SttState.ready)
    row = _row(factory)
    assert row is not None
    assert (row.stt_state, row.stt_model_name) == ("ready", "fake")


def test_nothing_is_written_between_ticks_until_the_interval_has_passed(
    factory: sessionmaker[Session], settings: Settings
) -> None:  # design row 26: "Written on the interval, not every tick"
    clock = Clock()
    reporter = StatusReporter(factory, settings, clock=clock)
    assert reporter.tick(SttState.ready)
    for _ in range(59):  # 4 minutes 55 s of 5 s ticks
        clock.advance(5)
        assert not reporter.tick(SttState.ready)
    row = _row(factory)
    assert row is not None and row.last_seen_at == T0
    clock.advance(5)  # 5 minutes
    assert reporter.tick(SttState.ready)
    row = _row(factory)
    assert row is not None and row.last_seen_at == T0 + timedelta(seconds=300)
    assert row.started_at == T0
    assert _count(factory) == 1


def test_a_state_change_is_written_at_once(factory: sessionmaker[Session], settings: Settings) -> None:
    clock = Clock()
    reporter = StatusReporter(factory, settings, clock=clock)
    reporter.tick(SttState.starting)
    clock.advance(30)
    assert reporter.tick(SttState.model_missing)
    row = _row(factory)
    assert row is not None and (row.stt_state, row.last_seen_at) == ("model_missing", T0 + timedelta(seconds=30))


def test_a_restart_overwrites_the_one_row(factory: sessionmaker[Session], settings: Settings) -> None:
    first = Clock()
    StatusReporter(factory, settings, clock=first).tick(SttState.ready)
    second = Clock()
    second.advance(3600)
    StatusReporter(factory, settings, clock=second).tick(SttState.starting)
    row = _row(factory)
    assert _count(factory) == 1
    assert row is not None and (row.started_at, row.stt_state) == (second.now, "starting")


def test_a_failed_write_is_logged_without_the_connection_string_and_retried(
    settings: Settings, caplog: pytest.LogCaptureFixture, factory: sessionmaker[Session]
) -> None:
    clock = Clock()
    calls: list[int] = []

    def broken() -> Session:
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("stmt", {}, Exception("postgresql+psycopg://u:hunter2@h/db refused"))
        return factory()

    reporter = StatusReporter(broken, settings, clock=clock)  # type: ignore[arg-type]
    with caplog.at_level(logging.ERROR, logger="voiceintake.worker.status"):
        assert not reporter.tick(SttState.ready)
    assert "OperationalError" in caplog.text
    assert "hunter2" not in caplog.text and "postgresql" not in caplog.text
    assert _row(factory) is None
    clock.advance(5)  # the next tick retries, not 5 minutes later
    assert reporter.tick(SttState.ready)
    assert _row(factory) is not None


def test_an_unreadable_identity_still_reports_the_state(
    factory: sessionmaker[Session], settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    bad = settings.model_copy(
        update={"STT_ENGINE": "fake", "VI_ALLOW_FAKES": True, "FAKE_FIXTURES": "/nonexistent/secret-path.json"}
    )
    with caplog.at_level(logging.ERROR, logger="voiceintake.worker.status"):
        assert StatusReporter(factory, bad, clock=Clock()).tick(SttState.ready)
    row = _row(factory)
    assert row is not None and (row.stt_state, row.stt_model_name, row.stt_model_version) == ("ready", None, None)
    assert "ValueError" in caplog.text and "secret-path" not in caplog.text


# --- the worker loop -------------------------------------------------------------------------------------------


def _run(settings: Settings, tmp_path: Path, until: Callable[[], bool], **kw: Any) -> None:
    stop = threading.Event()
    t = threading.Thread(
        target=worker.run_forever,
        args=(stop,),
        kwargs={
            "settings": settings,
            "alive_file": tmp_path / "alive",
            "interval_s": 0.05,
            "idle_s": 0.05,
            "engine_factory": lambda _s: FakeEngine(),
            **kw,
        },
    )
    t.start()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not until():
        time.sleep(0.05)
    stop.set()
    t.join(10)
    assert not t.is_alive()


def test_the_worker_writes_ready_when_the_engine_is_created(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    def ready() -> bool:
        row = _row(factory)
        return row is not None and row.stt_state == "ready"

    _run(settings, tmp_path, ready)
    assert ready()


def test_the_worker_writes_starting_while_the_engine_is_created_then_the_change(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    release = threading.Event()

    def slow(_s: Settings) -> SttEngine:
        release.wait(10)
        return FakeEngine()

    def starting() -> bool:
        row = _row(factory)
        return row is not None and row.stt_state == "starting"

    def ready() -> bool:
        row = _row(factory)
        return row is not None and row.stt_state == "ready"

    stop = threading.Event()
    t = threading.Thread(
        target=worker.run_forever,
        args=(stop,),
        kwargs={
            "settings": settings,
            "alive_file": tmp_path / "alive",
            "interval_s": 0.05,
            "idle_s": 0.05,
            "engine_factory": slow,
        },
    )
    t.start()
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not starting():
            time.sleep(0.05)
        assert starting()
        release.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not ready():
            time.sleep(0.05)
        assert ready()  # at once on the change: the injected clock never reaches the 5 min interval
    finally:
        release.set()
        stop.set()
        t.join(10)


def test_a_failed_status_write_does_not_stop_the_worker(
    session: Session,
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    job = make_job(session, make_recording(session), JobKind.transcribe, JobStatus.queued)
    session.commit()

    attempts: list[int] = []

    def failing_session() -> Session:
        attempts.append(1)
        raise OperationalError("stmt", {}, Exception("postgresql+psycopg://u:hunter2@h/db refused"))

    original_init = StatusReporter.__init__

    def init(self: StatusReporter, _f: Any, *a: Any, **kw: Any) -> None:
        original_init(self, failing_session, *a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(StatusReporter, "__init__", init)

    def done() -> bool:
        with factory() as s:
            return s.get_one(Job, job.id).status == "done" and len(attempts) >= 3

    with caplog.at_level(logging.ERROR, logger="voiceintake.worker.status"):
        _run(settings, tmp_path, done)
    assert done()  # jobs kept processing, and the write was retried on later ticks
    assert "hunter2" not in caplog.text and "postgresql" not in caplog.text
    assert _row(factory) is None


def test_a_clock_injected_into_the_loop_stamps_the_row(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    frozen = Clock()

    def written() -> bool:
        row = _row(factory)
        return row is not None and row.stt_state == "ready"

    _run(settings, tmp_path, written, clock=frozen)
    row = _row(factory)
    assert row is not None and (row.started_at, row.last_seen_at) == (T0, T0)


def test_model_missing_is_retried_and_ready_follows(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    calls: list[int] = []

    def flaky(_s: Settings) -> SttEngine:
        calls.append(1)
        if len(calls) == 1:
            raise ModelMissingError(f"{tmp_path}/secret-folder is missing")
        return FakeEngine()

    states: list[str] = []

    def ready() -> bool:
        row = _row(factory)
        if row is not None and (not states or states[-1] != row.stt_state):
            states.append(row.stt_state)
        return bool(states) and states[-1] == "ready"

    _run(settings, tmp_path, ready, engine_factory=flaky, engine_retry_s=0.3)
    assert len(calls) >= 2
    assert states[-1] == "ready"
