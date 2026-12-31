# SPDX-License-Identifier: AGPL-3.0-or-later
"""The worker with the real `create_engine` and a missing or wrong model folder (design D1, D9, tasks 1.7, 1.9)."""

import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from db_helpers import make_job, make_recording
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from voiceintake import metrics
from voiceintake.config import Settings
from voiceintake.db.enums import JobKind, JobStatus
from voiceintake.db.models import Job, Transcript, WorkerStatus
from voiceintake.stt import create_engine
from voiceintake.stt.engine import SttEngine
from voiceintake.stt.model_files import FLUID_REPO, FLUID_REVISION, MARKER, RECOGNIZER_FILES, VAD_NAME
from voiceintake.worker import __main__ as worker
from voiceintake.worker.status import WORKER_ROW_ID


@pytest.fixture
def factory(session: Session) -> sessionmaker[Session]:
    return sessionmaker(session.get_bind(), expire_on_commit=False)


def _model_folder(root: Path, *, marker: str = FLUID_REVISION, without: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name in (*RECOGNIZER_FILES, VAD_NAME):
        if name != without:
            (root / name).write_bytes(b"x")
    (root / MARKER).write_text(marker + "\n")
    return root


def _run(
    settings: Settings, tmp_path: Path, until: Callable[[], bool], engine_factory: Callable[[Settings], SttEngine]
) -> None:
    stop = threading.Event()
    t = threading.Thread(
        target=worker.run_forever,
        args=(stop,),
        kwargs={
            "settings": settings,
            "alive_file": tmp_path / "alive",
            "interval_s": 0.05,
            "idle_s": 0.05,
            "engine_retry_s": 0.1,
            "engine_factory": engine_factory,
        },
    )
    t.start()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not until():
        time.sleep(0.05)
    stop.set()
    t.join(10)
    assert not t.is_alive()


def _check(
    session: Session,
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model_dir: Path | None,
    *,
    status: str,
    code: str,
) -> None:
    job = make_job(session, make_recording(session), JobKind.transcribe, JobStatus.queued, max_attempts=3)
    session.commit()
    added: list[object] = []
    monkeypatch.setattr(metrics.jobs_failed, "add", lambda *a, **kw: added.append(a))

    def settled() -> bool:
        with factory() as s:
            row = s.get(WorkerStatus, WORKER_ROW_ID)
            return row is not None and row.stt_state == status and s.get_one(Job, job.id).error_code == code

    _run(settings, tmp_path, settled, lambda s: create_engine(s, model_dir=model_dir))
    with factory() as s:
        j = s.get_one(Job, job.id)
        assert (j.status, j.attempts, j.error_code) == ("queued", 0, code)  # deferred, no attempt used
        assert s.scalar(select(func.count()).select_from(Transcript)) == 0
        row = s.get_one(WorkerStatus, WORKER_ROW_ID)
        assert row.stt_state == status
        shown = f"{row.stt_model_name} {row.stt_model_version} {j.last_error}"
        assert str(tmp_path) not in shown
    assert added == []  # a deferral is not a failure


@pytest.fixture
def fluid(settings: Settings) -> Settings:
    return settings.model_copy(update={"STT_ENGINE": "parakeet", "STT_MODEL": FLUID_REPO})


def test_a_folder_without_the_encoder_weights_defers_with_model_missing(
    session: Session,
    factory: sessionmaker[Session],
    fluid: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # design row 21
    folder = _model_folder(tmp_path / "model", without="encoder-model.onnx.data")
    _check(session, factory, fluid, tmp_path, monkeypatch, folder, status="model_missing", code="model_missing")


def test_a_folder_marked_for_another_commit_defers_with_model_missing(
    session: Session,
    factory: sessionmaker[Session],
    fluid: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = _model_folder(tmp_path / "model", marker="0" * 40)
    _check(session, factory, fluid, tmp_path, monkeypatch, folder, status="model_missing", code="model_missing")


def test_an_absent_folder_defers_with_model_missing(
    session: Session,
    factory: sessionmaker[Session],
    fluid: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _check(
        session,
        factory,
        fluid,
        tmp_path,
        monkeypatch,
        tmp_path / "nothing",
        status="model_missing",
        code="model_missing",
    )


def test_the_old_stt_model_gives_config_error_and_defers_with_transcribe_error(
    session: Session,
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # design row 31
    old = settings.model_copy(update={"STT_ENGINE": "parakeet", "STT_MODEL": "nvidia/parakeet-tdt-0.6b-v3"})
    folder = _model_folder(tmp_path / "model")  # a complete folder does not help: the model name is refused
    _check(session, factory, old, tmp_path, monkeypatch, folder, status="config_error", code="transcribe_error")
