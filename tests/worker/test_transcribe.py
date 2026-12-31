# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from db_helpers import make_job, make_recording, make_transcript
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from stt.test_audio import write_wav
from stt.test_parakeet import FakeRecognizer, FakeVad, paths

from voiceintake import metrics, telemetry
from voiceintake.config import Settings
from voiceintake.db import queue
from voiceintake.db.enums import ErrorCode, JobKind, JobStatus, TranscriptStatus
from voiceintake.db.models import Job, Recording, Transcript
from voiceintake.stt.engine import ModelInfo, SttEngine, TranscriptionResult
from voiceintake.stt.fake import FakeEngine
from voiceintake.stt.parakeet import ParakeetEngine
from voiceintake.stt.writers import parse_front_matter
from voiceintake.worker import __main__ as worker
from voiceintake.worker import transcribe as transcribe_module
from voiceintake.worker.transcribe import _start_transcript, fail_without_engine, process_one


@pytest.fixture
def factory(session: Session) -> sessionmaker[Session]:
    return sessionmaker(session.get_bind(), expire_on_commit=False)


def _fresh(factory: sessionmaker[Session]) -> Session:
    return factory()


def _queue(session: Session, **kw: object) -> tuple[Recording, Job]:
    rec = make_recording(session, **kw)
    job = make_job(session, rec, JobKind.transcribe, JobStatus.queued, max_attempts=3)
    session.commit()
    return rec, job


def _audio(tmp_path: Path, rec: Recording, data: bytes = b"audio") -> None:
    path = tmp_path / "raw-data" / f"{rec.id}.mp3"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    rec.raw_path = str(path)


def test_happy_path(session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> None:
    rec, job = _queue(session, recorded_at=datetime(2026, 11, 9, 16, 47, tzinfo=UTC))
    old = make_transcript(session, rec, TranscriptStatus.superseded, version=1)
    session.commit()
    out = tmp_path / "out"
    assert process_one(factory, FakeEngine(duration_s=4.0), settings, transcripts_dir=out)
    with _fresh(factory) as s:
        t = s.scalars(select(Transcript).where(Transcript.status == "done")).one()
        assert t.version == 2 and t.id != old.id
        assert (t.engine, t.model_name, t.model_version, t.language) == ("fake", "fake/model", "0", "en")
        assert t.processing_s is not None and t.rtf == pytest.approx(t.processing_s / 4.0)
        assert t.md_path is not None and t.json_path is not None
        assert Path(t.md_path).exists() and Path(t.json_path).exists()
        fm = parse_front_matter(Path(t.md_path).read_text())
        r = s.get_one(Recording, rec.id)
        assert r.duration_s == 4.0
        assert fm["recording_id"] == str(rec.id)
        assert fm["original_name"] == r.original_name
        assert fm["device_path"] == r.device_path
        assert datetime.fromisoformat(fm["recorded_at"]) == r.recorded_at
        assert fm["duration_s"] == r.duration_s
        assert (fm["engine"], fm["model"], fm["model_version"], fm["language"]) == ("fake", "fake/model", "0", "en")
        assert datetime.fromisoformat(fm["created_at"]) == t.created_at
        j = s.get_one(Job, job.id)
        assert j.status == "done" and j.attempts == 1
        tag = s.scalars(select(Job).where(Job.kind == "tag")).one()
        assert tag.status == "queued" and tag.transcript_id == t.id and tag.recording_id == rec.id


def test_backfill_transcript_preserves_null_device_path(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, _ = _queue(session, device_path=None, origin="backfill")
    assert process_one(factory, FakeEngine(), settings, transcripts_dir=tmp_path)
    with _fresh(factory) as s:
        done = s.scalars(select(Transcript).where(Transcript.recording_id == rec.id)).one()
        r = s.get_one(Recording, rec.id)
        assert r.device_path is None
        assert done.md_path is not None
        assert parse_front_matter(Path(done.md_path).read_text())["device_path"] is None


def test_nothing_to_do(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> None:
    assert not process_one(factory, FakeEngine(), settings, transcripts_dir=tmp_path)


def test_skips_when_done_transcript_exists(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, job = _queue(session)
    make_transcript(session, rec, TranscriptStatus.done, model_name="fake/model", model_version="0")
    session.commit()
    engine = FakeEngine()
    assert process_one(factory, engine, settings, transcripts_dir=tmp_path)
    assert engine.calls == []
    with _fresh(factory) as s:
        assert s.get_one(Job, job.id).status == "done"
        assert s.scalars(select(Job).where(Job.kind == "tag")).first() is None
        assert s.scalars(select(Transcript)).all().__len__() == 1


def test_decode_error_fails_and_next_job_runs(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    bad, bad_job = _queue(session)
    _audio(tmp_path, bad, b"\x00random bytes, not audio" * 50)
    good, good_job = _queue(session)
    _audio(tmp_path, good)
    session.commit()

    class Mixed(FakeEngine):
        def transcribe(self, audio_path: Path) -> TranscriptionResult:
            self.decode = audio_path.name == f"{bad.id}.mp3"
            return super().transcribe(audio_path)

    engine = Mixed()
    assert process_one(factory, engine, settings, transcripts_dir=tmp_path / "out")
    assert process_one(factory, engine, settings, transcripts_dir=tmp_path / "out")
    with _fresh(factory) as s:
        j = s.get_one(Job, bad_job.id)
        assert (j.status, j.error_code, j.attempts) == ("failed", "decode_error", 1)
        t = s.scalars(select(Transcript).where(Transcript.recording_id == bad.id)).one()
        assert (t.status, t.error_code) == ("failed", "decode_error")
        assert s.get_one(Job, good_job.id).status == "done"


def test_other_errors_requeue_then_fail(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, job = _queue(session)

    class Broken:
        info = FakeEngine().info

        def __init__(self, exc: Exception) -> None:
            self.exc = exc

        def transcribe(self, audio_path: Path) -> TranscriptionResult:
            raise self.exc

    assert process_one(factory, Broken(OSError("disk")), settings, transcripts_dir=tmp_path)
    with _fresh(factory) as s:
        j = s.get_one(Job, job.id)
        assert (j.status, j.error_code, j.last_error) == ("queued", "io_error", "disk")
        assert s.scalars(select(Transcript)).one().status == "failed"
        j.run_after = datetime.now(UTC)
        j.attempts = 2
        s.commit()
    assert process_one(factory, Broken(RuntimeError("boom")), settings, transcripts_dir=tmp_path)
    with _fresh(factory) as s:
        j = s.get_one(Job, job.id)
        assert (j.status, j.error_code) == ("failed", ErrorCode.transcribe_error.value)
        assert sorted(t.version for t in s.scalars(select(Transcript))) == [1, 2]


def test_missing_raw_file_is_io_error_and_retried(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, job = _queue(session)

    class Missing(FakeEngine):
        def transcribe(self, audio_path: Path) -> TranscriptionResult:
            raise FileNotFoundError(2, "No such file or directory", str(audio_path))

    assert process_one(factory, Missing(), settings, transcripts_dir=tmp_path)
    with _fresh(factory) as s:
        j = s.get_one(Job, job.id)
        assert (j.status, j.error_code, j.attempts) == ("queued", "io_error", 1)
        assert j.run_after > datetime.now(UTC)  # backoff
        assert s.scalars(select(Transcript)).one().error_code == "io_error"


def test_commit_failure_after_write_removes_the_files(
    session: Session,
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec, job = _queue(session)
    out = tmp_path / "out"
    real_write = transcribe_module.write_transcript

    def boom(*a: object, **kw: object) -> None:  # the files are published, then the COMMIT fails
        real_write(*a, **kw)  # pyright: ignore[reportArgumentType]
        raise RuntimeError("db went away")

    monkeypatch.setattr(transcribe_module, "write_transcript", boom)
    assert process_one(factory, FakeEngine(), settings, transcripts_dir=out)
    assert list(out.iterdir()) == []
    with _fresh(factory) as s:
        j = s.get_one(Job, job.id)
        assert (j.status, j.error_code, j.last_error) == ("queued", "transcribe_error", "db went away")
        t = s.scalars(select(Transcript)).one()
        assert (t.status, t.md_path, t.json_path) == ("failed", None, None)
        assert s.scalars(select(Job).where(Job.kind == "tag")).first() is None


def test_write_failure_is_io_error(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    _queue(session)
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert process_one(factory, FakeEngine(), settings, transcripts_dir=blocker / "sub")
    with _fresh(factory) as s:
        assert s.scalars(select(Job)).one().error_code == "io_error"


def test_lease_expiry_then_reprocess(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec = make_recording(session)
    job = make_job(
        session,
        rec,
        JobKind.transcribe,
        JobStatus.running,
        attempts=1,
        max_attempts=3,
        lease_until=datetime.now(UTC) - timedelta(seconds=5),
    )
    make_transcript(session, rec, TranscriptStatus.running, version=1)
    session.commit()
    with _fresh(factory) as s:
        assert queue.reap_expired(s) == 1
        s.commit()
        assert s.scalars(select(Transcript)).one().error_code == "lease_expired"
        assert s.get_one(Job, job.id).status == "queued"
    assert process_one(factory, FakeEngine(), settings, transcripts_dir=tmp_path)
    with _fresh(factory) as s:
        done = s.scalars(select(Transcript).where(Transcript.status == "done")).one()
        assert done.version == 2
        assert s.get_one(Job, job.id).attempts == 2


def test_leftover_running_transcript_is_failed(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, _ = _queue(session)
    make_transcript(session, rec, TranscriptStatus.running, version=1)
    session.commit()
    assert process_one(factory, FakeEngine(), settings, transcripts_dir=tmp_path)
    with _fresh(factory) as s:
        rows = {t.version: t for t in s.scalars(select(Transcript))}
        assert (rows[1].status, rows[1].error_code) == ("failed", "lease_expired")
        assert rows[2].status == "done"


def test_heartbeat_keeps_lease(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, job = _queue(session)
    fast = settings.model_copy(update={"JOB_LEASE_S": 1, "JOB_HEARTBEAT_S": 0.1})
    reaped: list[int] = []

    class Slow(FakeEngine):
        def transcribe(self, audio_path: Path) -> TranscriptionResult:
            for _ in range(15):
                time.sleep(0.1)
                with _fresh(factory) as s:
                    reaped.append(queue.reap_expired(s))
                    s.commit()
            return super().transcribe(audio_path)

    assert process_one(factory, Slow(), fast, transcripts_dir=tmp_path)
    assert sum(reaped) == 0
    with _fresh(factory) as s:
        assert s.get_one(Job, job.id).status == "done"


def test_stale_claim_drops_result(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, job = _queue(session)

    class Reaped(FakeEngine):
        def transcribe(self, audio_path: Path) -> TranscriptionResult:
            with _fresh(factory) as s:  # reaped and reclaimed by someone else
                j = s.get_one(Job, job.id)
                j.attempts = 2
                s.commit()
            return super().transcribe(audio_path)

    assert process_one(factory, Reaped(), settings, transcripts_dir=tmp_path)
    with _fresh(factory) as s:
        j = s.get_one(Job, job.id)
        assert (j.status, j.attempts) == ("running", 2)
        assert s.scalars(select(Transcript)).one().status == "running"
        assert s.scalars(select(Job).where(Job.kind == "tag")).first() is None


def test_stale_claim_cannot_start_a_transcript(
    session: Session, factory: sessionmaker[Session], settings: Settings
) -> None:
    rec, job = _queue(session)
    old = queue.claim(session, JobKind.transcribe, lease_s=settings.JOB_LEASE_S)
    assert old is not None and old.claim_token is not None
    new_token = uuid.uuid4()
    with _fresh(factory) as s:
        s.get_one(Job, job.id).claim_token = new_token
        s.commit()

    with pytest.raises(queue.StaleClaim):
        with factory() as s:
            _start_transcript(s, rec.id, job.id, old.attempts, old.claim_token, FakeEngine())
    with _fresh(factory) as s:
        assert s.scalars(select(Transcript).where(Transcript.recording_id == rec.id)).all() == []


def test_stale_claim_leaves_existing_transcript_files_untouched(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, job = _queue(session)
    out = tmp_path / "out"
    out.mkdir()
    existing = [out / f"{rec.id}.md", out / f"{rec.id}.json"]
    for f in existing:
        f.write_text("original")

    class Reaped(FakeEngine):
        def transcribe(self, audio_path: Path) -> TranscriptionResult:
            with _fresh(factory) as s:
                s.get_one(Job, job.id).attempts = 2
                s.commit()
            return super().transcribe(audio_path)

    assert process_one(factory, Reaped(), settings, transcripts_dir=out)
    assert [f.read_text() for f in existing] == ["original", "original"]


def test_stale_claim_on_failure_path(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, job = _queue(session)

    class Reaped(FakeEngine):
        def transcribe(self, audio_path: Path) -> TranscriptionResult:
            with _fresh(factory) as s:
                s.get_one(Job, job.id).attempts = 2
                s.commit()
            raise OSError("x")

    assert process_one(factory, Reaped(), settings, transcripts_dir=tmp_path)
    with _fresh(factory) as s:
        assert s.get_one(Job, job.id).status == "running"


def test_fail_without_engine(session: Session, factory: sessionmaker[Session], settings: Settings) -> None:
    rec, job = _queue(session)
    assert fail_without_engine(factory, settings, "offline", delay_s=3600)
    assert not fail_without_engine(factory, settings, "offline")  # deferred: not claimable yet
    with _fresh(factory) as s:
        j = s.get_one(Job, job.id)
        assert (j.status, j.error_code, j.last_error, j.attempts) == ("queued", "model_download_failed", "offline", 0)
        assert j.run_after > datetime.now(UTC) + timedelta(seconds=3000)


def test_fail_without_engine_is_not_counted_as_a_failure(
    session: Session, factory: sessionmaker[Session], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _queue(session)
    added: list[object] = []
    monkeypatch.setattr(metrics.jobs_failed, "add", lambda *a, **kw: added.append(a))
    assert fail_without_engine(factory, settings, "offline")
    assert added == []


def test_fail_without_engine_never_exhausts_jobs(
    session: Session, factory: sessionmaker[Session], settings: Settings
) -> None:
    rec, job = _queue(session)
    for _ in range(5):  # max_attempts is 3
        with _fresh(factory) as s:
            s.get_one(Job, job.id).run_after = datetime.now(UTC)
            s.commit()
        assert fail_without_engine(factory, settings, "offline", delay_s=60)
    with _fresh(factory) as s:
        j = s.get_one(Job, job.id)
        assert (j.status, j.attempts) == ("queued", 0)


def _run_loop(settings: Settings, tmp_path: Path, until, **kw: object) -> None:  # noqa: ANN001
    stop = threading.Event()
    t = threading.Thread(
        target=worker.run_forever,
        args=(stop,),
        kwargs={"settings": settings, "alive_file": tmp_path / "alive", "interval_s": 0.05, "idle_s": 0.05, **kw},
    )
    t.start()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not until():
        time.sleep(0.05)
    stop.set()
    t.join(10)
    assert not t.is_alive()


def test_main_loop_processes_job(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, job = _queue(session)

    def done() -> bool:
        with _fresh(factory) as s:
            return s.get_one(Job, job.id).status == "done"

    _run_loop(settings, tmp_path, done, engine_factory=lambda _s: FakeEngine())
    assert done()


def test_main_loop_config_error_stops_retrying(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, job = _queue(session)
    calls: list[int] = []

    def bad(_s: Settings) -> SttEngine:
        calls.append(1)
        raise ValueError("unknown STT_ENGINE 'nope'")

    def seen() -> bool:
        with _fresh(factory) as s:
            j = s.get_one(Job, job.id)
            return j.error_code == "transcribe_error" and "engine configuration error" in (j.last_error or "")

    _run_loop(settings, tmp_path, seen, engine_factory=bad, engine_retry_s=0.1)
    with _fresh(factory) as s:
        j = s.get_one(Job, job.id)
        assert (j.status, j.attempts, j.error_code) == ("queued", 0, "transcribe_error")
        assert "unknown STT_ENGINE" in (j.last_error or "")
    assert len(calls) == 1


def test_shutdown_does_not_wait_forever_for_a_blocked_engine(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, job = _queue(session)
    entered, release = threading.Event(), threading.Event()

    class Blocking(FakeEngine):
        def transcribe(self, audio_path: Path) -> TranscriptionResult:
            entered.set()
            release.wait(10)
            return super().transcribe(audio_path)

    stop = threading.Event()
    before = set(threading.enumerate())
    t = threading.Thread(
        target=worker.run_forever,
        args=(stop,),
        kwargs={
            "settings": settings,
            "alive_file": tmp_path / "alive",
            "interval_s": 0.05,
            "idle_s": 0.05,
            "engine_factory": lambda _s: Blocking(),
            "join_timeout_s": 0.3,
        },
    )
    t.start()
    try:
        assert entered.wait(10)
        started = time.monotonic()
        stop.set()
        t.join(5)
        assert not t.is_alive()
        assert time.monotonic() - started < 3
    finally:
        release.set()
        # the abandoned transcribe thread still finishes its job; let it, so it doesn't race the fixture's teardown
        for leftover in set(threading.enumerate()) - before:
            leftover.join(10)


def test_main_loop_does_not_claim_while_engine_starting(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, job = _queue(session)
    release = threading.Event()

    def slow(_s: Settings) -> SttEngine:
        release.wait(5)
        return FakeEngine()

    alive = tmp_path / "alive"
    _run_loop(settings, tmp_path, lambda: alive.exists() and time.sleep(0.3) is None, engine_factory=slow)
    release.set()
    with _fresh(factory) as s:
        j = s.get_one(Job, job.id)
        assert (j.status, j.attempts) == ("queued", 0)


def test_job_span_tree_and_stt_metrics(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, _ = _queue(session)
    wav = tmp_path / "raw-data" / "a.wav"
    wav.parent.mkdir(exist_ok=True)
    write_wav(wav, 4.0, 16000)
    rec.raw_path = str(wav)
    session.commit()
    telemetry.reset_telemetry_for_tests()
    telemetry.init_telemetry(
        "vi-worker",
        Settings(_env_file=None, LOGS_DIR=str(tmp_path / "logs"), OTEL_EXPORTER_OTLP_ENDPOINT=""),  # pyright: ignore[reportCallIssue]
    )
    try:
        engine = ParakeetEngine(
            paths(tmp_path),
            threads=1,
            chunk_max_s=30,
            info=ModelInfo("parakeet", "m", "v1"),
            vad=FakeVad(),
            recognizer=FakeRecognizer(),
        )
        assert process_one(factory, engine, settings, transcripts_dir=tmp_path / "out")
        path = telemetry.jsonl_path()
        telemetry.shutdown_telemetry()
    finally:
        telemetry.reset_telemetry_for_tests()
    assert path is not None
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    spans = {r["name"]: r for r in rows if r["kind"] == "span"}
    job_span = spans["transcribe.job"]
    assert job_span["attributes"]["stt.model"] == "m"
    assert job_span["attributes"]["stt.audio_seconds"] == pytest.approx(4.0, abs=0.05)
    for name in ("stt.decode", "stt.vad", "stt.recognize"):
        assert spans[name]["parent_span_id"] == job_span["span_id"], name
        assert spans[name]["trace_id"] == job_span["trace_id"]
        assert spans[name]["attributes"]["stt.model"] == "m"
    metric_rows = {r["name"]: r for r in rows if r["kind"] == "metric"}
    assert metric_rows["vi.stt.audio_seconds"]["value"] == pytest.approx(4.0, abs=0.05)
    assert metric_rows["vi.stt.audio_seconds"]["attributes"] == {"stt.model": "m"}
    assert metric_rows["vi.stt.rtf"]["count"] == 1


def test_audio_path_outside_raw_data_is_io_error(
    session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rec, job = _queue(session)
    outside = tmp_path / "elsewhere.mp3"
    outside.write_bytes(b"audio")
    rec.raw_path = str(outside)
    session.commit()

    class MustNotRun(FakeEngine):
        def transcribe(self, audio_path: Path) -> TranscriptionResult:
            raise AssertionError("the engine must never see a path outside RAW_DATA_DIR")

    assert process_one(factory, MustNotRun(), settings, transcripts_dir=tmp_path / "out")
    with _fresh(factory) as s:
        j = s.get_one(Job, job.id)
        assert (j.status, j.error_code) == ("queued", "io_error")
