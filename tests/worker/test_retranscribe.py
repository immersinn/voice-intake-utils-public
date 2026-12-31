# SPDX-License-Identifier: AGPL-3.0-or-later
"""Re-transcription after a model switch (adopt-fluid-speech-pro tasks 3.3 to 3.5; design D2, D3, D4, D6).

Two fake engines with different identities stand for the old and the new model: the first run leaves a `done`
transcript of the old one, the second replaces it.
"""

import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from db_helpers import make_recording, make_transcript, wait_for_lock_wait
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from voiceintake.config import Settings
from voiceintake.db import queue
from voiceintake.db.enums import JobKind, JobStatus, TranscriptStatus
from voiceintake.db.models import Job, Recording, Transcript
from voiceintake.stt.engine import ModelInfo, Segment, TranscriptionResult
from voiceintake.stt.fake import FakeEngine
from voiceintake.stt.writers import parse_front_matter
from voiceintake.transfer.backfill import BACKFILL_REASON
from voiceintake.transfer.run import _sync_transcript_device_path  # pyright: ignore[reportPrivateUsage]
from voiceintake.worker import transcribe as transcribe_module
from voiceintake.worker.transcribe import process_one

OLD = ModelInfo("fake", "fake/int8", "1")
NEW = ModelInfo("fake", "fake/pro", "2")
THIRD = ModelInfo("fake", "fake/next", "3")


class Eng(FakeEngine):
    def __init__(self, info: ModelInfo, text: str = "some words") -> None:
        super().__init__(segments=(Segment(0.0, 1.0, text),), duration_s=2.0)
        self.info = info


@dataclass
class Env:
    session: Session
    factory: sessionmaker[Session]
    settings: Settings
    out: Path
    rec: Recording

    def run(self, engine: FakeEngine) -> bool:
        """Queue a `transcribe` job (an active one is reused) and process one."""
        with self.factory() as s:
            queue.enqueue(s, JobKind.transcribe, self.rec.id)
            s.execute(  # an earlier failure backed the job off: it is due now
                update(Job).where(Job.kind == "transcribe", Job.status == "queued").values(run_after=datetime.now(UTC))
            )
            s.commit()
        return process_one(self.factory, engine, self.settings, transcripts_dir=self.out)

    def transcripts(self) -> dict[int, Transcript]:
        with self.factory() as s:
            return {t.version: t for t in s.scalars(select(Transcript).where(Transcript.recording_id == self.rec.id))}

    def done(self) -> Transcript:
        (done,) = [t for t in self.transcripts().values() if t.status == "done"]
        return done

    def jobs(self, kind: str) -> list[Job]:
        with self.factory() as s:
            return list(
                s.scalars(select(Job).where(Job.kind == kind, Job.recording_id == self.rec.id).order_by(Job.id))
            )

    @property
    def md(self) -> Path:
        return self.out / f"{self.rec.id}.md"

    @property
    def json(self) -> Path:
        return self.out / f"{self.rec.id}.json"

    def kept(self, version: int, suffix: str) -> Path:
        return self.out / "_superseded" / f"{self.rec.id}.v{version}.{suffix}"

    def snapshot(self) -> tuple[bytes, bytes]:
        return self.md.read_bytes(), self.json.read_bytes()

    def set_job(self, job_id: int, **values: object) -> None:
        with self.factory() as s:
            s.execute(update(Job).where(Job.id == job_id).values(**values))
            s.commit()


@pytest.fixture
def factory(session: Session) -> sessionmaker[Session]:
    return sessionmaker(session.get_bind(), expire_on_commit=False)


@pytest.fixture
def env(session: Session, factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> Env:
    rec = make_recording(session, device_path=None)
    audio = tmp_path / "raw-data" / f"{rec.id}.mp3"
    audio.parent.mkdir(exist_ok=True)
    audio.write_bytes(b"audio")
    rec.raw_path = str(audio)
    session.commit()
    out = tmp_path / "out"
    return Env(session, factory, settings.model_copy(update={"TRANSCRIPTS_DIR": str(out)}), out, rec)


def _switched(env: Env) -> tuple[bytes, bytes]:
    """A recording with a `done` transcript of OLD; returns its files' bytes."""
    assert env.run(Eng(OLD, "old words"))
    return env.snapshot()


def test_the_switch_replaces_the_transcript_and_keeps_the_old_one(env: Env) -> None:
    md, js = _switched(env)
    old_id = env.done().id
    assert env.run(Eng(NEW, "new words"))
    rows = env.transcripts()
    assert {v: t.status for v, t in rows.items()} == {1: "superseded", 2: "done"}
    old, new = rows[1], rows[2]
    assert old.id == old_id and new.id != old_id
    assert old.supersede_reason == "model switch: fake/int8 1 -> fake/pro 2" and new.supersede_reason is None
    assert (old.md_path, old.json_path) == (str(env.kept(1, "md")), str(env.kept(1, "json")))
    assert env.kept(1, "md").read_bytes() == md and env.kept(1, "json").read_bytes() == js
    assert (new.md_path, new.json_path) == (str(env.md), str(env.json))
    meta = parse_front_matter(env.md.read_text())
    assert (meta["model"], meta["model_version"]) == ("fake/pro", "2") and "new words" in env.md.read_text()
    assert (new.model_name, new.model_version) == ("fake/pro", "2")
    assert [j.status for j in env.jobs("transcribe")] == ["done", "done"]
    (tag,) = [j for j in env.jobs("tag") if j.status == "queued"]
    assert len(env.jobs("tag")) == 1 and tag.transcript_id == new.id  # the queued tag job follows the new transcript
    assert sorted(p.name for p in (env.out / "_superseded").iterdir()) == [
        f"{env.rec.id}.v1.json",
        f"{env.rec.id}.v1.md",
    ]


def test_a_running_tag_job_is_left_to_the_tag_worker(env: Env) -> None:
    _switched(env)
    old_id = env.done().id
    (tag,) = env.jobs("tag")
    env.set_job(tag.id, status=JobStatus.running.value, attempts=1)
    assert env.run(Eng(NEW))
    (only,) = env.jobs("tag")
    assert (only.id, only.status, only.transcript_id) == (tag.id, "running", old_id)


def test_a_decode_failure_leaves_the_old_transcript_current_and_untouched(env: Env) -> None:
    before = _switched(env)
    assert env.run(FakeEngine(raise_decode_error=True))
    assert env.snapshot() == before
    assert not (env.out / "_superseded").exists()
    rows = env.transcripts()
    assert rows[1].status == "done" and (rows[2].status, rows[2].error_code) == ("failed", "decode_error")
    assert env.done().id == rows[1].id


def _fail_after_the_files(patch: pytest.MonkeyPatch) -> None:
    """The step after the new files are published fails, as a COMMIT that fails does: every write was flushed before."""
    real_write = transcribe_module.write_transcript

    def write_then_fail(*a: object, **kw: object) -> None:
        real_write(*a, **kw)  # pyright: ignore[reportArgumentType]
        raise RuntimeError("db went away")

    patch.setattr(transcribe_module, "write_transcript", write_then_fail)


def test_a_commit_failure_restores_the_files_and_the_tag_job(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _switched(env)
    (tag,) = env.jobs("tag")
    _fail_after_the_files(monkeypatch)
    assert env.run(Eng(NEW, "new words"))
    assert env.snapshot() == before
    assert list((env.out / "_superseded").iterdir()) == []
    rows = env.transcripts()
    assert (rows[1].status, rows[1].supersede_reason, rows[1].md_path) == ("done", None, str(env.md))
    assert rows[2].status == "failed"
    (same,) = env.jobs("tag")
    assert (same.id, same.transcript_id) == (tag.id, rows[1].id)
    assert [(j.status, j.error_code) for j in env.jobs("transcribe")][-1] == ("queued", "transcribe_error")


def _commit_fails(patch: pytest.MonkeyPatch, *, committed: bool, check_fails: bool = False) -> None:
    """The switch's COMMIT raises; with `committed` the server committed first (its reply was lost)."""
    real_write, real_commit = transcribe_module.write_transcript, Session.commit
    armed: list[bool] = []

    def write(*a: object, **kw: object) -> None:
        real_write(*a, **kw)  # pyright: ignore[reportArgumentType]
        armed.append(True)

    def commit(self: Session) -> None:
        if not armed:
            return real_commit(self)
        armed.clear()
        if committed:
            real_commit(self)
        else:
            self.rollback()
        if check_fails:
            patch.setattr(
                Session, "get_one", lambda *_a, **_kw: (_ for _ in ()).throw(OperationalError("x", {}, Exception()))
            )
        raise OperationalError("COMMIT", {}, Exception("server closed the connection unexpectedly"))

    patch.setattr(transcribe_module, "write_transcript", write)
    patch.setattr(Session, "commit", commit)


def test_a_commit_whose_reply_is_lost_keeps_the_recorded_switch(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    # Copilot on PR 52: the server committed but the client saw an error; restoring then put the old text under the new
    # `done` row and deleted the copies the `superseded` row names. The database is asked first.
    before = _switched(env)
    _commit_fails(monkeypatch, committed=True)
    assert env.run(Eng(NEW, "new words"))
    monkeypatch.undo()
    rows = env.transcripts()
    assert (rows[1].status, rows[2].status) == ("superseded", "done")
    assert env.snapshot() != before and b"new words" in env.md.read_bytes()
    assert rows[1].md_path == str(env.kept(1, "md"))
    assert env.kept(1, "md").read_bytes() == before[0]  # the copy the superseded row names is still there
    assert [j.status for j in env.jobs("transcribe")][-1] == "done"


def test_a_commit_that_did_not_reach_the_server_restores_the_files(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _switched(env)
    _commit_fails(monkeypatch, committed=False)
    assert env.run(Eng(NEW, "new words"))
    monkeypatch.undo()
    assert env.snapshot() == before
    assert list((env.out / "_superseded").iterdir()) == []
    assert env.done().version == 1


def test_a_commit_outcome_nobody_can_read_keeps_both_versions(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _switched(env)
    _commit_fails(monkeypatch, committed=False, check_fails=True)
    assert env.run(Eng(NEW, "new words"))
    monkeypatch.undo()
    assert b"new words" in env.md.read_bytes()  # nothing was moved: a person reconciles from the log
    assert env.kept(1, "md").read_bytes() == before[0]


def test_the_recording_stays_locked_until_the_old_files_are_restored(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    # Copilot on PR 52: a rollback before the restore released the recording lock while <id>.md still held the new
    # text, so a waiting reader or tag worker could read it through the old row.
    before = _switched(env)
    real_restore = transcribe_module._restore_old_files  # pyright: ignore[reportPrivateUsage]
    locked: list[bool] = []

    def restore(kept: list[tuple[Path, Path, bool]]) -> None:
        with env.factory() as other:
            try:
                other.execute(select(Recording).where(Recording.id == env.rec.id).with_for_update(nowait=True))
                locked.append(False)
            except OperationalError:
                locked.append(True)
            other.rollback()
        real_restore(kept)

    _fail_after_the_files(monkeypatch)
    monkeypatch.setattr(transcribe_module, "_restore_old_files", restore)
    assert env.run(Eng(NEW, "new words"))
    assert locked == [True]
    assert env.snapshot() == before


def test_a_failed_flush_publishes_no_file(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    # Copilot on PR 53: a failed ORM flush rolls the transaction back at once and releases the recording lock, so every
    # database write must reach the database before a new file is published.
    before = _switched(env)
    published: list[object] = []

    def flush_fails(session: object, *_a: object, **_kw: object) -> None:
        session.rollback()  # pyright: ignore[reportAttributeAccessIssue]  # what SQLAlchemy does when a flush fails
        raise IntegrityError("INSERT INTO jobs", {}, Exception("duplicate key"))

    monkeypatch.setattr(transcribe_module, "enqueue", flush_fails)
    monkeypatch.setattr(transcribe_module, "write_transcript", lambda *a, **_kw: published.append(a))
    assert env.run(Eng(NEW, "new words"))
    assert published == []
    assert env.snapshot() == before
    assert list((env.out / "_superseded").iterdir()) == []  # this attempt's copies are gone


def test_a_failed_flush_does_not_restore_over_a_transfers_rewrite(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    # Copilot on PR 53, round 2: the failed flush has released the lock, so a transfer may rewrite the live files'
    # front matter before the handler runs; nothing was published, so nothing may be copied back over them.
    _switched(env)

    def flush_fails(session: object, *_a: object, **_kw: object) -> None:
        session.rollback()  # pyright: ignore[reportAttributeAccessIssue]  # the lock is released here
        env.md.write_bytes(env.md.read_bytes() + b"\n<!-- device_path rewritten by a transfer -->\n")
        raise IntegrityError("INSERT INTO jobs", {}, Exception("duplicate key"))

    monkeypatch.setattr(transcribe_module, "enqueue", flush_fails)
    assert env.run(Eng(NEW, "new words"))
    assert b"rewritten by a transfer" in env.md.read_bytes()


def test_a_kill_after_the_rename_and_before_the_commit_is_completed_by_the_retry(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    md, js = _switched(env)
    real_write = transcribe_module.write_transcript

    def boom(*a: object, **kw: object) -> None:
        real_write(*a, **kw)  # pyright: ignore[reportArgumentType]
        raise RuntimeError("killed")

    with monkeypatch.context() as crash:  # the process dies: no restore runs, the commit never happens
        crash.setattr(transcribe_module, "write_transcript", boom)
        crash.setattr(transcribe_module, "_restore_old_files", lambda _kept: None)
        assert env.run(Eng(NEW, "new words"))
    assert b"new words" in env.md.read_bytes()  # the live file already holds the new text
    assert env.kept(1, "md").read_bytes() == md  # the original is safe
    assert env.transcripts()[1].status == "done"  # while the database still points at it
    (job,) = [j for j in env.jobs("transcribe") if j.status == "queued"]
    env.set_job(job.id, run_after=datetime.now(UTC))

    assert process_one(env.factory, Eng(NEW, "new words"), env.settings, transcripts_dir=env.out)
    assert env.kept(1, "md").read_bytes() == md and env.kept(1, "json").read_bytes() == js
    rows = env.transcripts()
    assert (rows[1].status, rows[1].md_path) == ("superseded", str(env.kept(1, "md")))
    assert rows[1].supersede_reason == "model switch: fake/int8 1 -> fake/pro 2"
    assert env.done().version == 3 and b"new words" in env.md.read_bytes()


def test_a_restore_that_fails_keeps_the_superseded_copy_for_the_retry(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # code-review of PR 47: the commit fails and putting the original back over <id>.md fails too (disk full): the
    # copy in _superseded/ is then the only copy of the old text and must stay, so the retry completes the switch.
    md, js = _switched(env)
    real_copy = transcribe_module._copy_through_temp  # pyright: ignore[reportPrivateUsage]

    def copy(source: Path, dest: Path) -> None:
        if dest.parent.name != "_superseded":  # a restore over the live file
            raise OSError(28, "No space left on device")
        real_copy(source, dest)

    with monkeypatch.context() as fail:
        _fail_after_the_files(fail)
        fail.setattr(transcribe_module, "_copy_through_temp", copy)
        assert env.run(Eng(NEW, "new words"))
    assert b"new words" in env.md.read_bytes()  # the restore failed
    assert env.kept(1, "md").read_bytes() == md and env.kept(1, "json").read_bytes() == js  # the original is kept
    assert env.transcripts()[1].status == "done"

    (job,) = [j for j in env.jobs("transcribe") if j.status == "queued"]
    env.set_job(job.id, run_after=datetime.now(UTC))
    assert process_one(env.factory, Eng(NEW, "new words"), env.settings, transcripts_dir=env.out)
    rows = env.transcripts()
    assert (rows[1].status, rows[1].md_path) == ("superseded", str(env.kept(1, "md")))
    assert env.kept(1, "md").read_bytes() == md and env.done().version == 3


def test_an_existing_copy_naming_another_model_fails_and_touches_nothing(env: Env) -> None:
    before = _switched(env)
    copy = env.kept(1, "md")
    copy.parent.mkdir()
    foreign = before[0].replace(b'"fake/int8"', b'"someone/else"')
    assert foreign != before[0]
    copy.write_bytes(foreign)
    assert env.run(Eng(NEW, "new words"))
    assert env.snapshot() == before
    assert copy.read_bytes() == foreign and not env.kept(1, "json").exists()
    rows = env.transcripts()
    assert rows[1].status == "done" and rows[2].status == "failed"
    assert [(j.status, j.error_code) for j in env.jobs("transcribe")][-1] == ("queued", "transcribe_error")


@pytest.mark.parametrize("suffix", ["md", "json"])
@pytest.mark.parametrize("content", [b"not a transcript", b"\xff\xfe", b'{"model": "fake/int8"}'])
def test_an_unreadable_or_incomplete_existing_copy_fails_and_touches_nothing(
    env: Env, suffix: str, content: bytes
) -> None:
    before = _switched(env)
    copy = env.kept(1, suffix)
    copy.parent.mkdir()
    copy.write_bytes(content)
    assert env.run(Eng(NEW))
    assert env.snapshot() == before and copy.read_bytes() == content
    assert [p.name for p in copy.parent.iterdir()] == [copy.name]
    assert env.transcripts()[1].status == "done"


def test_a_failed_copy_removes_the_copy_already_made(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _switched(env)
    real = transcribe_module._copy_through_temp  # pyright: ignore[reportPrivateUsage]
    calls: list[Path] = []

    def second_fails(source: Path, dest: Path) -> None:
        calls.append(dest)
        if len(calls) == 2:
            raise OSError("disk full")
        real(source, dest)

    monkeypatch.setattr(transcribe_module, "_copy_through_temp", second_fails)
    assert env.run(Eng(NEW))
    assert env.snapshot() == before and list((env.out / "_superseded").iterdir()) == []
    assert [(j.status, j.error_code) for j in env.jobs("transcribe")][-1] == ("queued", "io_error")


def test_a_stale_claim_writes_nothing(env: Env) -> None:
    before = _switched(env)
    jobs = env.jobs("transcribe")

    class Reaped(Eng):
        def transcribe(self, audio_path: Path) -> TranscriptionResult:
            with env.factory() as s:  # reaped and reclaimed by someone else
                s.execute(update(Job).where(Job.kind == "transcribe", Job.status == "running").values(attempts=9))
                s.commit()
            return super().transcribe(audio_path)

    assert env.run(Reaped(NEW))
    assert env.snapshot() == before
    assert not (env.out / "_superseded").exists()
    assert env.done().version == 1 and len(jobs) == 1


def test_a_duplicate_job_for_a_current_transcript_does_no_work(env: Env) -> None:
    before = _switched(env)
    again = Eng(OLD, "other words")
    assert env.run(again)
    assert again.calls == [] and env.snapshot() == before
    assert [j.status for j in env.jobs("transcribe")] == ["done", "done"]
    assert len(env.transcripts()) == 1 and not (env.out / "_superseded").exists()


def test_a_recording_discarded_after_queueing_is_not_re_transcribed(env: Env) -> None:
    before = _switched(env)
    with env.factory() as s:
        s.get_one(Recording, env.rec.id).discarded_at = datetime.now(UTC)
        s.commit()
    engine = Eng(NEW)
    assert env.run(engine)
    assert engine.calls == [] and env.snapshot() == before
    assert env.done().model_name == "fake/int8" and env.jobs("transcribe")[-1].status == "done"


def test_a_first_transcription_of_a_discarded_recording_still_runs(env: Env) -> None:
    with env.factory() as s:
        s.get_one(Recording, env.rec.id).discarded_at = datetime.now(UTC)
        s.commit()
    assert env.run(Eng(OLD))
    assert env.done().model_name == "fake/int8"


def test_the_backfilled_v1_file_is_untouched_when_version_2_is_replaced(env: Env) -> None:
    backfilled = env.out / "_superseded" / f"{env.rec.id}.v1.md"
    backfilled.parent.mkdir(parents=True)
    backfilled.write_text("imported transcript")
    make_transcript(
        env.session,
        env.rec,
        TranscriptStatus.superseded,
        version=1,
        engine="faster-whisper",
        model_name="small.en",
        md_path=str(backfilled),
        supersede_reason=BACKFILL_REASON,
    )
    env.session.commit()
    _switched(env)
    assert env.done().version == 2
    assert env.run(Eng(NEW))
    assert backfilled.read_text() == "imported transcript"
    rows = env.transcripts()
    assert (rows[1].md_path, rows[1].supersede_reason) == (str(backfilled), BACKFILL_REASON)
    assert rows[2].md_path == str(env.kept(2, "md")) and env.kept(2, "md").is_file()
    assert env.done().version == 3


def test_a_later_switch_writes_version_4_and_keeps_2_and_3_with_their_reasons(env: Env) -> None:
    make_transcript(env.session, env.rec, TranscriptStatus.superseded, version=1, supersede_reason=BACKFILL_REASON)
    env.session.commit()
    first, second = _switched(env), None
    assert env.run(Eng(NEW, "new words"))
    second = env.snapshot()
    assert env.run(Eng(THIRD, "third words"))
    rows = env.transcripts()
    assert {v: t.status for v, t in rows.items()} == {1: "superseded", 2: "superseded", 3: "superseded", 4: "done"}
    assert rows[2].supersede_reason == "model switch: fake/int8 1 -> fake/pro 2"
    assert rows[3].supersede_reason == "model switch: fake/pro 2 -> fake/next 3"
    assert env.kept(2, "md").read_bytes() == first[0] and env.kept(3, "md").read_bytes() == second[0]
    assert b"third words" in env.md.read_bytes()


def test_a_transfer_filling_device_path_before_the_switch_is_kept(env: Env) -> None:
    _switched(env)
    with env.factory() as s:
        rec = s.get_one(Recording, env.rec.id)
        rec.device_path = "REC_FILE/Thoughts/x.mp3"
        _sync_transcript_device_path(s, rec, env.settings)
        s.commit()
    assert env.run(Eng(NEW))
    assert parse_front_matter(env.md.read_text())["device_path"] == "REC_FILE/Thoughts/x.mp3"


def test_a_transfer_filling_device_path_during_the_switch_rewrites_the_new_files(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _switched(env)
    real_write = transcribe_module.write_transcript
    transfer: list[threading.Thread] = []

    def transfer_thread() -> None:
        with env.factory() as s:
            rec = s.get_one(Recording, env.rec.id)
            rec.device_path = "REC_FILE/Thoughts/x.mp3"
            _sync_transcript_device_path(s, rec, env.settings)  # its flush waits for the switch's recording lock
            s.commit()

    def write_then_let_the_transfer_wait(*args: object, **kwargs: object) -> tuple[Path, Path]:
        paths = real_write(*args, **kwargs)  # pyright: ignore[reportArgumentType]
        thread = threading.Thread(target=transfer_thread)
        transfer.append(thread)
        thread.start()
        wait_for_lock_wait(env.session.get_bind())  # type: ignore[arg-type]
        return paths

    monkeypatch.setattr(transcribe_module, "write_transcript", write_then_let_the_transfer_wait)
    assert env.run(Eng(NEW))
    transfer[0].join(10)
    assert not transfer[0].is_alive()
    assert parse_front_matter(env.md.read_text())["device_path"] == "REC_FILE/Thoughts/x.mp3"
    assert parse_front_matter(env.md.read_text())["model"] == "fake/pro"
    assert parse_front_matter(env.kept(1, "md").read_text())["device_path"] is None
    with env.factory() as s:
        assert s.get_one(Recording, env.rec.id).device_path == "REC_FILE/Thoughts/x.mp3"


# ---------------------------------------------------------------------------------------------- telemetry (row 17)


def _provider(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(transcribe_module, "get_tracer", lambda name: provider.get_tracer(name))
    return exporter


POISON = "POISONED-TRANSCRIPT-TEXT-77"


def test_the_job_span_carries_the_replaced_version_and_no_text(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    assert env.run(Eng(OLD, POISON))
    exporter = _provider(monkeypatch)
    assert env.run(Eng(NEW, POISON))
    (job_span,) = [s for s in exporter.get_finished_spans() if s.name == "transcribe.job"]
    attrs = dict(job_span.attributes or {})
    assert attrs["stt.model"] == "fake/pro" and attrs["vi.transcript.replaced_version"] == 1
    everything = " ".join(s.to_json() for s in exporter.get_finished_spans())
    assert POISON not in everything and "model switch" not in everything and "fake/int8 1" not in everything


def test_a_first_transcription_has_no_replaced_version(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    exporter = _provider(monkeypatch)
    assert env.run(Eng(OLD, POISON))
    (job_span,) = exporter.get_finished_spans()
    assert "vi.transcript.replaced_version" not in (job_span.attributes or {})


def test_failure_paths_put_no_transcript_text_on_the_span(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _switched(env)
    exporter = _provider(monkeypatch)

    def boom(*_a: object, **_kw: object) -> None:
        raise RuntimeError("db went away")

    with monkeypatch.context() as patched:
        patched.setattr(transcribe_module, "enqueue", boom)
        assert env.run(Eng(NEW, POISON))
    assert env.run(FakeEngine(raise_decode_error=True))
    copy = env.kept(1, "md")
    copy.parent.mkdir(exist_ok=True)
    copy.write_bytes(before[0].replace(b'"fake/int8"', b'"someone/else"'))  # an existing copy of another model
    assert env.run(Eng(NEW, POISON))
    spans = [s for s in exporter.get_finished_spans() if s.name == "transcribe.job"]
    assert len(spans) == 3
    for span in spans:
        assert "vi.transcript.replaced_version" not in (span.attributes or {})
        assert POISON not in span.to_json()
