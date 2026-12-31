# SPDX-License-Identifier: AGPL-3.0-or-later
"""A recording transcribed before the recorder held it (a backfill) gets its `device_path` from a later transfer; the
transcript's front matter must then say so too (round 15 Q3). The race with the transcribe job is covered as well."""

import hashlib
import logging
import threading
import uuid
from pathlib import Path

import pytest
from db_helpers import make_job, make_recording, make_transcript
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker
from transfer_helpers import go, put

from voiceintake.config import Settings
from voiceintake.db.enums import JobKind, JobStatus, RecordingOrigin, TranscriptStatus
from voiceintake.db.models import Recording, Transcript
from voiceintake.stt.engine import Segment, TranscriptionResult, TranscriptMeta
from voiceintake.stt.fake import FakeEngine
from voiceintake.stt.writers import parse_front_matter, write_transcript
from voiceintake.transfer.device import DeviceInfo
from voiceintake.worker import transcribe as transcribe_mod
from voiceintake.worker.transcribe import process_one

DATA = b"backfilled audio"
DEVICE_REL = "REC_FILE/Thoughts/note.mp3"


def backfilled(session: Session, settings: Settings, *, transcribed: bool) -> Recording:
    rec = make_recording(
        session,
        sha256=hashlib.sha256(DATA).hexdigest(),
        size_bytes=len(DATA),
        original_name="note.mp3",
        device_path=None,
        source_folder=None,
        origin=RecordingOrigin.backfill.value,
    )
    if transcribed:
        result = TranscriptionResult(segments=(Segment(0.0, 1.0, "hello there", ()),), duration_s=1.0, language="en")
        t = make_transcript(session, rec, TranscriptStatus.done)
        meta = TranscriptMeta(rec.id, "note.mp3", None, None, 1.0, "fake", "fake/model", "0", "en", t.created_at)
        md, js = write_transcript(Path(settings.TRANSCRIPTS_DIR), meta, result)
        t.md_path, t.json_path = str(md), str(js)
    session.commit()
    return rec


def test_duplicate_transfer_updates_the_front_matter(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], session: Session
) -> None:
    rec = backfilled(session, settings, transcribed=True)
    md = Path(session.scalars(select(Transcript.md_path)).one() or "")
    before = md.read_text()
    assert parse_front_matter(before)["device_path"] is None
    put(device, DEVICE_REL, DATA)
    run = go(device, settings, factory)
    assert (run.duplicates, run.archived) == (1, 1)
    session.expire_all()
    assert session.get_one(Recording, rec.id).device_path == DEVICE_REL
    after = md.read_text()
    assert parse_front_matter(after)["device_path"] == DEVICE_REL
    assert after == before.replace("device_path: null", f'device_path: "{DEVICE_REL}"')  # nothing else moved
    assert [p.name for p in md.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_missing_transcript_file_warns_and_the_transfer_succeeds(
    settings: Settings,
    device: DeviceInfo,
    factory: sessionmaker[Session],
    session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rec = backfilled(session, settings, transcribed=True)
    Path(session.scalars(select(Transcript.md_path)).one() or "").unlink()
    put(device, DEVICE_REL, DATA)
    with caplog.at_level(logging.WARNING, logger="voiceintake.transfer.run"):
        run = go(device, settings, factory)
    assert run.status == "succeeded" and run.archived == 1
    session.expire_all()
    assert session.get_one(Recording, rec.id).device_path == DEVICE_REL
    warnings = [r.getMessage() for r in caplog.records if "front matter" in r.getMessage()]
    assert len(warnings) == 1 and str(rec.id) in warnings[0] and "FileNotFoundError" in warnings[0]
    assert "hello there" not in warnings[0]


def test_unparsable_transcript_file_warns_and_is_left_alone(
    settings: Settings,
    device: DeviceInfo,
    factory: sessionmaker[Session],
    session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    backfilled(session, settings, transcribed=True)
    md = Path(session.scalars(select(Transcript.md_path)).one() or "")
    md.write_text("not a transcript\n")
    put(device, DEVICE_REL, DATA)
    with caplog.at_level(logging.WARNING, logger="voiceintake.transfer.run"):
        run = go(device, settings, factory)
    assert run.status == "succeeded"
    assert md.read_text() == "not a transcript\n"
    assert any("ValueError" in r.getMessage() for r in caplog.records)


def test_no_transcript_yet_writes_nothing(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], session: Session
) -> None:
    rec = backfilled(session, settings, transcribed=False)
    put(device, DEVICE_REL, DATA)
    assert go(device, settings, factory).archived == 1
    session.expire_all()
    assert session.get_one(Recording, rec.id).device_path == DEVICE_REL
    assert not Path(settings.TRANSCRIPTS_DIR).exists()


def _transcribe_job(session: Session, rec: Recording, settings: Settings) -> Path:
    raw = Path(settings.RAW_DATA_DIR) / f"{rec.id}.mp3"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(DATA)
    rec.raw_path = str(raw)
    make_job(session, rec, JobKind.transcribe, JobStatus.queued, max_attempts=3)
    session.commit()
    return raw


def _wait_for(condition, timeout: float = 20.0) -> None:  # noqa: ANN001
    deadline = threading.Event()
    for _ in range(int(timeout / 0.02)):
        if condition():
            return
        deadline.wait(0.02)
    raise AssertionError("condition not reached")


def _blocked_on_a_lock(engine: Engine) -> bool:
    with engine.connect() as conn:
        return bool(
            conn.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            ).scalar_one()
        )


def test_transfer_first_the_transcribe_job_reads_the_new_device_path(
    settings: Settings, factory: sessionmaker[Session], session: Session, tmp_path: Path, migrated_engine: Engine
) -> None:
    """The transfer's UPDATE holds the recording row; the job's read waits and then sees the filled `device_path`."""
    rec = backfilled(session, settings, transcribed=False)
    _transcribe_job(session, rec, settings)
    out = Path(settings.TRANSCRIPTS_DIR)
    with factory() as transfer:  # a transfer mid-run: row updated, not yet committed
        transfer.execute(text("UPDATE recordings SET device_path = :p WHERE id = :i"), {"p": DEVICE_REL, "i": rec.id})
        worker = threading.Thread(
            target=process_one, args=(factory, FakeEngine(), settings), kwargs={"transcripts_dir": out}
        )
        worker.start()
        _wait_for(lambda: _blocked_on_a_lock(migrated_engine))
        transfer.commit()
    worker.join(30)
    assert not worker.is_alive()
    md = Path(session.scalars(select(Transcript.md_path)).one() or "")
    assert parse_front_matter(md.read_text())["device_path"] == DEVICE_REL


def test_transcribe_first_the_transfer_rewrites_the_file_the_job_wrote(
    settings: Settings,
    device: DeviceInfo,
    factory: sessionmaker[Session],
    session: Session,
    migrated_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The job holds the recording row while it writes; the transfer waits, then finds the `done` transcript."""
    rec = backfilled(session, settings, transcribed=False)
    _transcribe_job(session, rec, settings)
    put(device, DEVICE_REL, DATA)
    real_write = transcribe_mod.write_transcript
    transfer_run: list[object] = []

    def write_while_the_transfer_waits(*args: object, **kwargs: object) -> tuple[Path, Path]:
        thread = threading.Thread(target=lambda: transfer_run.append(go(device, settings, factory)))
        thread.start()
        _wait_for(lambda: _blocked_on_a_lock(migrated_engine))
        written = real_write(*args, **kwargs)  # type: ignore[arg-type]
        transfer_run.append(thread)
        return written

    monkeypatch.setattr(transcribe_mod, "write_transcript", write_while_the_transfer_waits)
    assert process_one(factory, FakeEngine(), settings, transcripts_dir=Path(settings.TRANSCRIPTS_DIR))
    thread = next(t for t in transfer_run if isinstance(t, threading.Thread))
    thread.join(30)
    assert not thread.is_alive()
    session.expire_all()
    assert session.get_one(Recording, rec.id).device_path == DEVICE_REL
    md = Path(session.scalars(select(Transcript.md_path)).one() or "")
    assert parse_front_matter(md.read_text())["device_path"] == DEVICE_REL
    assert uuid.UUID(parse_front_matter(md.read_text())["recording_id"]) == rec.id
