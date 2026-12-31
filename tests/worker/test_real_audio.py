# SPDX-License-Identifier: AGPL-3.0-or-later
"""Worker tests on a real recording (phase 2 UAT remediation plan, items W1 to W3; UAT M2 steps 10 and 11).

The fixture is `tests/fixtures/audio/01a1e1b3-4b55-7734-9ca2-35e626daf0ad.mp3` (`261107_1220`, about 85.8 s).
Every test works on a copy in `tmp_path`, so nothing here touches `raw-data/`, `transcriptions/` or the live database:
the tests use the test database from `tests/conftest.py`.

* W1: a real worker process is killed (SIGKILL) while it holds the job, a second process finishes the job.
* W2: failure and Retry in-process through `process_one` and the API's retry endpoint.
* W3: the real Parakeet model on the same file (`slow`).
"""

import hashlib
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Self

import pytest
from db_helpers import make_job, make_recording, make_transcript
from fastapi.testclient import TestClient
from public_snapshot import IN_PUBLIC_SNAPSHOT
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session, sessionmaker

from voiceintake.api.app import create_app
from voiceintake.config import Settings
from voiceintake.db.enums import JobKind, JobStatus, TranscriptStatus
from voiceintake.db.models import Job, Recording, Transcript
from voiceintake.stt import create_engine
from voiceintake.stt.audio import TARGET_RATE, decode_audio
from voiceintake.stt.engine import DecodeError, TranscriptionResult
from voiceintake.stt.fake import FakeEngine
from voiceintake.stt.writers import parse_front_matter
from voiceintake.telemetry import reset_telemetry_for_tests
from voiceintake.worker.transcribe import process_one

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_AUDIO = REPO_ROOT / "tests" / "fixtures" / "audio" / "01a1e1b3-4b55-7734-9ca2-35e626daf0ad.mp3"
# In the private repository a missing recording is a mistake, and the tests fail (design D7 of publish-public-snapshot).
pytestmark = pytest.mark.skipif(
    IN_PUBLIC_SNAPSHOT, reason=f"not in the public snapshot: {REAL_AUDIO.relative_to(REPO_ROOT)}"
)
WORKER_PROC = Path(__file__).with_name("worker_proc.py")
NOT_AUDIO = b"this is not an audio file\n" * 2000
# a real worker process: short lease so the dead one is noticed fast (config requires heartbeat < lease)
LEASE_S, HEARTBEAT_S = 2, 1


@pytest.fixture(scope="module")
def real_duration_s() -> float:
    """What PyAV decodes from the fixture; everything below compares transcript durations with this."""
    duration = len(decode_audio(REAL_AUDIO)) / TARGET_RATE
    assert duration == pytest.approx(85.8, abs=0.1), "the fixture is not the 261107_1220 recording"
    return duration


@pytest.fixture
def factory(session: Session) -> sessionmaker[Session]:
    return sessionmaker(session.get_bind(), expire_on_commit=False)


@pytest.fixture
def client(settings: Settings, migrated_engine: object) -> Iterator[TestClient]:
    """The API with its lifespan, as in tests/api/conftest.py (a fixture there is not visible from this directory)."""
    reset_telemetry_for_tests()
    with TestClient(create_app(settings)) as c:
        yield c
    reset_telemetry_for_tests()


def _real_recording(session: Session, tmp_path: Path, *, audio: Path | None = REAL_AUDIO, **kw: Any) -> Recording:
    """A recording whose `raw_path` is a copy in `tmp_path`: a copy of `audio`, or nothing yet if `audio` is None."""
    rid = uuid.uuid7()
    raw = tmp_path / "raw-data" / f"{rid}.mp3"
    raw.parent.mkdir(exist_ok=True)
    if audio is not None:
        shutil.copyfile(audio, raw)
    values: dict[str, Any] = {
        "id": rid,
        "sha256": hashlib.sha256(REAL_AUDIO.read_bytes()).hexdigest(),
        "size_bytes": REAL_AUDIO.stat().st_size,
        "original_name": "261107_1220.mp3",
        "device_path": "REC_FILE/Thoughts/261107_1220.mp3",
        "recorded_at": datetime(2026, 11, 7, 12, 20, tzinfo=UTC),
        "raw_path": str(raw),
    }
    values.update(kw)
    return make_recording(session, **values)


def _queue_real(
    session: Session, tmp_path: Path, *, audio: Path | None = REAL_AUDIO, **kw: Any
) -> tuple[Recording, Job]:
    rec = _real_recording(session, tmp_path, audio=audio, **kw)
    job = make_job(session, rec, JobKind.transcribe, JobStatus.queued, max_attempts=3)
    session.commit()
    return rec, job


def _transcripts(factory: sessionmaker[Session], rec: Recording) -> list[tuple[int, str, str | None]]:
    with factory() as s:
        rows = s.scalars(select(Transcript).where(Transcript.recording_id == rec.id).order_by(Transcript.version))
        return [(t.version, t.status, t.error_code) for t in rows]


def _job(factory: sessionmaker[Session], job: Job) -> Job:
    with factory() as s:
        return s.get_one(Job, job.id)


def _snapshot(factory: sessionmaker[Session], rec: Recording) -> dict[str, list[dict[str, object]]]:
    """Every column of every row that belongs to the recording, to compare before and after."""

    def rows(model: type[Recording] | type[Transcript] | type[Job], where: Any) -> list[dict[str, object]]:
        with factory() as s:
            columns = [c.key for c in inspect(model).mapper.column_attrs]
            return [{c: getattr(row, c) for c in columns} for row in s.scalars(select(model).where(where))]

    return {
        "recording": rows(Recording, Recording.id == rec.id),
        "transcripts": rows(Transcript, Transcript.recording_id == rec.id),
        "jobs": rows(Job, Job.recording_id == rec.id),
    }


def _assert_done(
    factory: sessionmaker[Session], rec: Recording, transcripts_dir: Path, real_duration_s: float
) -> Transcript:
    """The recording's one `done` transcript has both files, and its duration is the real recording's."""
    with factory() as s:
        done = s.scalars(
            select(Transcript).where(
                Transcript.recording_id == rec.id, Transcript.status == TranscriptStatus.done.value
            )
        ).one()
        recording = s.get_one(Recording, rec.id)
    assert done.md_path == str(transcripts_dir / f"{rec.id}.md")
    assert done.json_path == str(transcripts_dir / f"{rec.id}.json")
    md, sidecar = transcripts_dir / f"{rec.id}.md", transcripts_dir / f"{rec.id}.json"
    assert md.is_file() and sidecar.is_file()
    fm = parse_front_matter(md.read_text())
    assert fm["duration_s"] == pytest.approx(real_duration_s, abs=0.1)
    assert fm["duration_s"] == pytest.approx(85.8, abs=0.1)
    assert (fm["recording_id"], fm["original_name"], fm["device_path"]) == (
        str(rec.id),
        "261107_1220.mp3",
        "REC_FILE/Thoughts/261107_1220.mp3",
    )
    assert datetime.fromisoformat(fm["recorded_at"]) == recording.recorded_at
    assert recording.duration_s == pytest.approx(real_duration_s, abs=0.1)
    assert done.rtf is not None and done.processing_s is not None
    assert f'"duration_s": {fm["duration_s"]}' in sidecar.read_text()
    return done


def _assert_one_tag_job(factory: sessionmaker[Session], rec: Recording, done: Transcript) -> None:
    with factory() as s:
        tag = s.scalars(select(Job).where(Job.kind == JobKind.tag.value)).one()
        assert (tag.recording_id, tag.transcript_id, tag.status) == (rec.id, done.id, JobStatus.queued.value)


def _retry(client: TestClient, rec: Recording) -> dict[str, Any]:
    r = client.post(f"/api/recordings/{rec.id}/retry", json={"stage": "transcribe"})
    assert r.status_code == 200, r.text
    return r.json()


def _make_runnable(factory: sessionmaker[Session], job: Job) -> None:
    with factory() as s:
        s.get_one(Job, job.id).run_after = datetime.now(UTC)
        s.commit()


class Crash(FakeEngine):
    """Decodes the real file, then fails like a model that dies mid-run."""

    def transcribe(self, audio_path: Path) -> TranscriptionResult:
        super().transcribe(audio_path)
        raise RuntimeError("model crashed")


# --- W1: restart mid-job, real process kill ---------------------------------------------------------------------------


class WorkerProcess:
    """`worker_proc.py` in its own interpreter; leaving the `with` block always kills it if it is still alive."""

    def __init__(self, name: str, mode: str, tmp_path: Path, env: dict[str, str]) -> None:
        self.name = name
        self.marker = tmp_path / f"{name}.decoded"
        self.log_path = tmp_path / f"{name}.log"
        self._cmd = [sys.executable, str(WORKER_PROC), mode, str(tmp_path / f"{name}.alive"), str(self.marker)]
        self._env = env
        self._cwd = tmp_path
        self._log: BinaryIO | None = None
        self.proc: subprocess.Popen[bytes] | None = None

    def __enter__(self) -> Self:
        self._log = self.log_path.open("wb")
        self.proc = subprocess.Popen(  # noqa: S603 -- the current interpreter running a repo-owned helper, fixed argv
            self._cmd, env=self._env, cwd=self._cwd, stdout=self._log, stderr=subprocess.STDOUT
        )
        return self

    def __exit__(self, *exc: object) -> None:
        try:
            if self.proc is not None and self.proc.poll() is None:
                self.proc.kill()
            if self.proc is not None:
                self.proc.wait(timeout=10)
        finally:
            if self._log is not None:
                self._log.close()

    def output(self) -> str:
        return self.log_path.read_text(errors="replace")[-3000:]

    def kill(self) -> int:
        """SIGKILL: no handler runs, no lease is released, nothing is flushed."""
        assert self.proc is not None and self.proc.poll() is None, f"{self.name} exited early:\n{self.output()}"
        self.proc.send_signal(signal.SIGKILL)
        return self.proc.wait(timeout=10)

    def stop(self) -> int:
        """SIGTERM, as `docker compose stop` sends it; the worker is expected to exit 0 on its own."""
        assert self.proc is not None
        self.proc.terminate()
        try:
            return self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)
            pytest.fail(f"{self.name} ignored SIGTERM for 15 s:\n{self.output()}")

    def wait_for(self, predicate: Callable[[], bool], what: str, timeout_s: float) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            assert self.proc is not None
            if self.proc.poll() is not None:
                pytest.fail(f"{self.name} exited ({self.proc.returncode}) while waiting for {what}:\n{self.output()}")
            if predicate():
                return
            time.sleep(0.1)
        pytest.fail(f"timed out after {timeout_s:.0f} s waiting for {what}; {self.name} output:\n{self.output()}")


def test_killed_worker_mid_job_is_recovered_by_a_second_process(
    session: Session,
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    real_duration_s: float,
) -> None:
    rec, job = _queue_real(session, tmp_path)
    # unrelated recordings: one fully done, one deferred (queued, not runnable yet); neither may change
    finished = _real_recording(session, tmp_path, sha256=uuid.uuid4().hex * 2)
    make_transcript(session, finished, TranscriptStatus.done, version=1, engine="fake", language="en")
    make_job(session, finished, JobKind.transcribe, JobStatus.done, attempts=1, max_attempts=3)
    deferred = _real_recording(session, tmp_path, sha256=uuid.uuid4().hex * 2)
    make_job(
        session,
        deferred,
        JobKind.transcribe,
        JobStatus.queued,
        max_attempts=3,
        run_after=datetime.now(UTC) + timedelta(hours=1),
    )
    session.commit()
    unrelated = (finished, deferred)
    before = [_snapshot(factory, r) for r in unrelated]

    transcripts_dir = Path(settings.TRANSCRIPTS_DIR)
    env = {
        **os.environ,
        "DATABASE_URL": settings.database_url,
        "TRANSCRIPTS_DIR": str(transcripts_dir),
        "LOGS_DIR": settings.LOGS_DIR,
        "RAW_DATA_DIR": settings.RAW_DATA_DIR,
        "OTEL_EXPORTER_OTLP_ENDPOINT": "",
        "JOB_LEASE_S": str(LEASE_S),
        "JOB_HEARTBEAT_S": str(HEARTBEAT_S),
    }

    def transcript_running() -> bool:
        return (1, TranscriptStatus.running.value, None) in _transcripts(factory, rec)

    with WorkerProcess("first", "block", tmp_path, env) as first:
        first.wait_for(lambda: transcript_running() and first.marker.exists(), "the job to be running", 30)
        assert _job(factory, job).status == JobStatus.running.value
        assert first.kill() == -signal.SIGKILL
    # a dead process leaves the job and the transcript exactly as they were: nothing recorded the crash
    assert _job(factory, job).status == JobStatus.running.value
    assert _transcripts(factory, rec) == [(1, TranscriptStatus.running.value, None)]
    assert list(transcripts_dir.glob("*")) == []

    with WorkerProcess("second", "finish", tmp_path, env) as second:
        second.wait_for(lambda: _job(factory, job).status == JobStatus.done.value, "the job to be done", 60)
        assert second.stop() == 0, second.output()
    assert second.marker.exists()

    assert _transcripts(factory, rec) == [
        (1, TranscriptStatus.failed.value, "lease_expired"),
        (2, TranscriptStatus.done.value, None),
    ]
    finished_job = _job(factory, job)
    assert (finished_job.status, finished_job.attempts, finished_job.error_code) == ("done", 2, None)
    assert "lease expired" in (finished_job.last_error or "")  # the reaper's note stays as the history of attempt 1
    done = _assert_done(factory, rec, transcripts_dir, real_duration_s)
    assert done.version == 2
    _assert_one_tag_job(factory, rec, done)
    assert sorted(p.name for p in transcripts_dir.glob("*")) == [f"{rec.id}.json", f"{rec.id}.md"]
    assert [_snapshot(factory, r) for r in unrelated] == before


# --- W2: failure and Retry with real audio ----------------------------------------------------------------------------


def test_undecodable_copy_fails_without_requeue_and_retry_fails_the_same_way(
    session: Session, factory: sessionmaker[Session], settings: Settings, client: TestClient, tmp_path: Path
) -> None:
    rec, job = _queue_real(session, tmp_path, audio=None)
    broken = Path(rec.raw_path)
    broken.write_bytes(NOT_AUDIO)  # still named .mp3, as a damaged recording would be
    with pytest.raises(DecodeError):
        decode_audio(broken)
    engine, out = FakeEngine(decode=True), tmp_path / "out"

    assert process_one(factory, engine, settings, transcripts_dir=out)
    failed = _job(factory, job)
    assert (failed.status, failed.error_code, failed.attempts) == ("failed", "decode_error", 1)
    assert "cannot decode" in (failed.last_error or "")
    assert _transcripts(factory, rec) == [(1, "failed", "decode_error")]
    assert not out.exists() or list(out.iterdir()) == []
    assert not process_one(factory, engine, settings, transcripts_dir=out)  # not requeued: nothing to claim

    detail = client.get(f"/api/recordings/{rec.id}").json()
    assert [(t["version"], t["status"], t["error_code"]) for t in detail["transcripts"]] == [
        (1, "failed", "decode_error")
    ]

    body = _retry(client, rec)  # the API's Retry; a decode_error "will fail again the same way" (UAT step 11)
    assert (body["id"], body["status"], body["attempts"], body["error_code"]) == (job.id, "queued", 0, None)
    assert "cannot decode" in body["last_error"]
    assert process_one(factory, engine, settings, transcripts_dir=out)
    failed = _job(factory, job)
    assert (failed.status, failed.error_code, failed.attempts) == ("failed", "decode_error", 1)
    assert _transcripts(factory, rec) == [(1, "failed", "decode_error"), (2, "failed", "decode_error")]
    assert engine.calls == [broken, broken]
    assert not process_one(factory, engine, settings, transcripts_dir=out)
    with factory() as s:
        assert s.scalars(select(Job).where(Job.kind == JobKind.tag.value)).first() is None
    assert client.post(f"/api/recordings/{rec.id}/retry", json={"stage": "transcribe"}).status_code == 200  # can go on


def test_missing_file_is_requeued_with_backoff_and_finishes_once_the_file_is_back(
    session: Session,
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    real_duration_s: float,
) -> None:
    rec, job = _queue_real(session, tmp_path, audio=None)
    raw, out = Path(rec.raw_path), tmp_path / "out"
    assert not raw.exists()
    engine = FakeEngine(decode=True)

    assert process_one(factory, engine, settings, transcripts_dir=out)
    waiting = _job(factory, job)
    assert (waiting.status, waiting.error_code, waiting.attempts) == ("queued", "io_error", 1)
    assert waiting.run_after > datetime.now(UTC) + timedelta(seconds=20)  # backoff, not an immediate retry
    assert _transcripts(factory, rec) == [(1, "failed", "io_error")]
    assert not process_one(factory, engine, settings, transcripts_dir=out)  # still backing off

    shutil.copyfile(REAL_AUDIO, raw)
    _make_runnable(factory, job)
    assert process_one(factory, engine, settings, transcripts_dir=out)
    finished = _job(factory, job)
    assert (finished.status, finished.attempts, finished.error_code) == ("done", 2, None)
    assert finished.last_error is not None  # the io_error message of attempt 1 is kept
    assert _transcripts(factory, rec) == [(1, "failed", "io_error"), (2, "done", None)]
    done = _assert_done(factory, rec, out, real_duration_s)
    _assert_one_tag_job(factory, rec, done)


def test_exhausted_job_retried_through_the_api_transcribes_the_real_file(
    session: Session,
    factory: sessionmaker[Session],
    settings: Settings,
    client: TestClient,
    tmp_path: Path,
    real_duration_s: float,
) -> None:
    rec, job = _queue_real(session, tmp_path)
    out = tmp_path / "out"
    for _ in range(3):  # max_attempts is 3: two requeues with backoff, then failed
        _make_runnable(factory, job)
        assert process_one(factory, Crash(decode=True), settings, transcripts_dir=out)
    exhausted = _job(factory, job)
    assert (exhausted.status, exhausted.attempts, exhausted.max_attempts) == ("failed", 3, 3)
    assert (exhausted.error_code, exhausted.last_error) == ("transcribe_error", "model crashed")
    assert [t[1:] for t in _transcripts(factory, rec)] == [("failed", "transcribe_error")] * 3
    assert not process_one(factory, FakeEngine(decode=True), settings, transcripts_dir=out)

    body = _retry(client, rec)
    assert (body["id"], body["status"], body["attempts"], body["error_code"]) == (job.id, "queued", 0, None)
    assert body["last_error"] == "model crashed"  # kept
    assert process_one(factory, FakeEngine(decode=True), settings, transcripts_dir=out)

    finished = _job(factory, job)
    assert (finished.status, finished.attempts, finished.error_code) == ("done", 1, None)
    assert [t[:2] for t in _transcripts(factory, rec)] == [(1, "failed"), (2, "failed"), (3, "failed"), (4, "done")]
    done = _assert_done(factory, rec, out, real_duration_s)
    assert done.version == 4
    _assert_one_tag_job(factory, rec, done)
    assert client.post(f"/api/recordings/{rec.id}/retry", json={"stage": "transcribe"}).status_code == 409  # done now


# --- W3: the real model -------------------------------------------------------------------------------------------


@pytest.mark.slow
def test_real_parakeet_on_the_real_recording(fluid_model_dir: Path, real_duration_s: float) -> None:
    engine = create_engine(Settings(_env_file=None, STT_THREADS=4), model_dir=fluid_model_dir)  # pyright: ignore[reportCallIssue]
    started = time.monotonic()
    result = engine.transcribe(REAL_AUDIO)
    elapsed = time.monotonic() - started
    segments = result.segments
    print(f"duration={result.duration_s:.2f}s elapsed={elapsed:.1f}s rtf={elapsed / result.duration_s:.3f}")
    print([(round(s.start, 1), round(s.end, 1), s.text[:40]) for s in segments])

    assert segments
    assert all(s.text.strip() for s in segments)
    assert " ".join(s.text for s in segments).strip()
    starts = [s.start for s in segments]
    assert starts == sorted(starts)
    assert any(s.start > 30 for s in segments), "chunks are not stitched to whole-recording time"
    assert result.duration_s == pytest.approx(real_duration_s, abs=0.1)
    assert result.duration_s == pytest.approx(85.8, abs=0.1)
    assert segments[-1].end <= result.duration_s + 0.5
    assert all(s.end >= s.start >= 0 for s in segments)
    assert elapsed / result.duration_s < 1.0
