# SPDX-License-Identifier: AGPL-3.0-or-later
"""Transfer run scenarios (tasks 4.2 to 4.5, 4.7)."""

import errno
import hashlib
import os
import shutil
import threading
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from transfer_helpers import go, put

from voiceintake.config import Settings
from voiceintake.db.enums import Trigger
from voiceintake.db.models import Job, Recording, TransferItem, TransferRun
from voiceintake.transfer import copy as copying
from voiceintake.transfer import run as runmod
from voiceintake.transfer.device import DeviceInfo
from voiceintake.transfer.run import run_transfer

NOT_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def recs(session: Session) -> list[Recording]:
    session.expire_all()
    return list(session.scalars(select(Recording).order_by(Recording.id)))


def items(session: Session) -> list[TransferItem]:
    session.expire_all()
    return list(session.scalars(select(TransferItem).order_by(TransferItem.id)))


def raw_files(settings: Settings) -> list[str]:
    return sorted(p.name for p in Path(settings.RAW_DATA_DIR).iterdir())


def test_happy_path(
    telemetry: None, settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], session: Session
) -> None:
    put(device, "REC_FILE/FOLDER01/261109_1647.mp3", b"one")
    put(device, "REC_FILE/ThoughtsAndSuch/b.mp3", b"two")
    put(device, "REC_FILE/ThoughtsAndSuch/c.WAV", b"three")
    put(device, "REC_FILE/RADIO01/r.mp3", b"radio")
    put(device, "ARCHIVE/old.mp3", b"old")
    put(device, "MUSIC/m.mp3", b"music")
    run = go(device, settings, factory)
    assert run.status == "succeeded"
    assert (run.discovered, run.copied, run.duplicates, run.failed, run.archived, run.archive_failed) == (
        3,
        3,
        0,
        0,
        3,
        0,
    )
    assert run.trace_id and run.ended_at and run.trigger == "cli" and run.device_id == "TESTDEV"
    rows = recs(session)
    assert len(rows) == 3
    for r in rows:
        assert r.status == "archived" and r.origin == "device" and r.trace_id
        assert r.pulled_at and r.verified_at and r.archived_at
        assert r.archive_path == f"ARCHIVE/{r.id}.{Path(r.original_name).suffix.lower()[1:]}"
        assert r.archive_path and (device.root / r.archive_path).is_file()
        assert Path(r.raw_path) == Path(settings.RAW_DATA_DIR) / Path(r.raw_path).name
        assert Path(r.raw_path).name.startswith(str(r.id))
        assert Path(r.raw_path).is_file()
        assert not (device.root / r.device_path).exists()  # type: ignore[arg-type]
    by_name = {r.original_name: r for r in rows}
    assert by_name["261109_1647.mp3"].recorded_at is not None
    assert by_name["b.mp3"].recorded_at is None
    assert by_name["c.WAV"].raw_path.endswith(".wav")
    assert by_name["b.mp3"].source_folder == "ThoughtsAndSuch"
    assert by_name["b.mp3"].device_path == "REC_FILE/ThoughtsAndSuch/b.mp3"
    its = items(session)
    assert {(i.copy_outcome, i.archive_outcome) for i in its} == {("copied", "archived")}
    assert all(i.run_id == run.id and i.archive_path for i in its)
    jobs = session.scalars(select(Job)).all()
    assert sorted(j.kind for j in jobs) == ["transcribe"] * 3 and {j.recording_id for j in jobs} == {r.id for r in rows}
    assert (device.root / "REC_FILE/RADIO01/r.mp3").exists() and (device.root / "MUSIC/m.mp3").exists()
    manifest = (Path(settings.RAW_DATA_DIR) / "manifest.csv").read_text().splitlines()
    assert manifest[0] == "recording_id,sha256,original_name,device_path,archive_path,recorded_at,origin"
    assert len(manifest) == 4
    assert [line.split(",")[0] for line in manifest[1:]] == sorted(str(r.id) for r in rows)
    assert not [n for n in raw_files(settings) if n.endswith(".tmp")]


def test_replug_no_new_files_and_same_content_back(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], session: Session
) -> None:
    put(device, "REC_FILE/a.mp3", b"same")
    go(device, settings, factory)
    run = go(device, settings, factory)
    assert (run.status, run.discovered, run.copied, run.failed) == ("succeeded", 0, 0, 0)
    rec = recs(session)[0]
    put(device, "REC_FILE/again/copy.mp3", b"same")
    run = go(device, settings, factory)
    assert (run.status, run.copied, run.duplicates, run.archived) == ("succeeded", 0, 1, 1)
    it = items(session)[-1]
    assert it.copy_outcome == "duplicate" and it.archive_path == f"ARCHIVE/{rec.id}__dup1.mp3"
    assert len(recs(session)) == 1 and recs(session)[0].archive_path == f"ARCHIVE/{rec.id}.mp3"
    put(device, "REC_FILE/x/copy2.mp3", b"same")
    go(device, settings, factory)
    assert items(session)[-1].archive_path == f"ARCHIVE/{rec.id}__dup2.mp3"
    assert len(list(session.scalars(select(Job)))) == 1


def test_excluded_folder_absent_ok(settings: Settings, device: DeviceInfo, factory: sessionmaker[Session]) -> None:
    put(device, "REC_FILE/a.mp3", b"a")
    run = go(device, settings, factory)
    assert run.status == "succeeded" and run.discovered == 1


def test_same_name_different_content(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], session: Session
) -> None:
    put(device, "REC_FILE/A/261109_1647.mp3", b"first")
    put(device, "REC_FILE/B/261109_1647.mp3", b"second")
    go(device, settings, factory)
    rows = recs(session)
    assert len(rows) == 2 and {r.original_name for r in rows} == {"261109_1647.mp3"}
    assert len({r.raw_path for r in rows}) == 2 and all(Path(r.raw_path).is_file() for r in rows)


def test_verify_mismatch_then_retry(
    settings: Settings,
    device: DeviceInfo,
    factory: sessionmaker[Session],
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = put(device, "REC_FILE/a.mp3", b"payload")
    real = copying.copy_atomic

    def corrupting(s: Path, tmp: Path, final: Path) -> None:
        real(s, tmp, final)
        final.write_bytes(b"corrupt")

    monkeypatch.setattr(copying, "copy_atomic", corrupting)
    run = go(device, settings, factory)
    assert (run.status, run.failed, run.copied, run.archived) == ("failed", 1, 0, 0)
    rec = recs(session)[0]
    assert rec.status == "failed" and rec.error_code == "verify_mismatch"
    assert not Path(rec.raw_path).exists() and src.exists()
    it = items(session)[0]
    assert (it.copy_outcome, it.archive_outcome, it.error_code, it.recording_id) == (
        "failed",
        "not_attempted",
        "verify_mismatch",
        rec.id,
    )
    assert session.scalar(select(func.count()).select_from(Job)) == 0
    monkeypatch.setattr(copying, "copy_atomic", real)
    run = go(device, settings, factory)
    assert run.status == "succeeded" and run.copied == 1
    rows = recs(session)
    assert len(rows) == 1 and rows[0].id == rec.id and rows[0].status == "archived" and rows[0].error_code is None
    assert items(session)[-1].copy_outcome == "retried"
    assert session.scalar(select(func.count()).select_from(Job)) == 1


def test_crash_between_rename_and_verified(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], session: Session
) -> None:
    put(device, "REC_FILE/a.mp3", b"crashy")
    rid = __import__("uuid").uuid7()
    raw = Path(settings.RAW_DATA_DIR)
    raw.mkdir(parents=True)
    (raw / f"{rid}.mp3").write_bytes(b"crashy")
    (raw / f".{rid}.tmp").write_bytes(b"partial")
    age(raw / f".{rid}.tmp")
    session.add(
        Recording(
            id=rid, sha256=sha(b"crashy"), size_bytes=6, original_name="a.mp3", device_path="REC_FILE/a.mp3",
            raw_path=str(raw / f"{rid}.mp3"), origin="device", status="discovered",
        )
    )  # fmt: skip
    session.commit()
    run = go(device, settings, factory)
    assert run.status == "succeeded"
    rows = recs(session)
    assert len(rows) == 1 and rows[0].id == rid and rows[0].status == "archived"
    assert raw_files(settings) == sorted([f"{rid}.mp3", ".manifest.lock", "manifest.csv"])
    assert items(session)[0].copy_outcome == "retried"


def test_duplicate_against_backfilled_row(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], session: Session
) -> None:
    rid = __import__("uuid").uuid7()
    session.add(
        Recording(
            id=rid, sha256=sha(b"old"), size_bytes=3, original_name="old.mp3", raw_path=f"raw-data/{rid}.mp3",
            origin="backfill", status="verified",
        )
    )  # fmt: skip
    session.commit()
    put(device, "REC_FILE/F/old.mp3", b"old")
    run = go(device, settings, factory)
    assert (run.copied, run.duplicates, run.archived) == (0, 1, 1)
    rec = recs(session)[0]
    assert rec.status == "archived" and rec.archive_path == f"ARCHIVE/{rid}.mp3"
    assert rec.device_path == "REC_FILE/F/old.mp3" and rec.archived_at
    assert session.scalar(select(func.count()).select_from(Job)) == 0


@NOT_ROOT
def test_archive_failure_then_retry(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], session: Session
) -> None:
    put(device, "REC_FILE/a.mp3", b"arch")
    put(device, "REC_FILE/b.mp3", b"arch2")
    (device.root / "ARCHIVE").mkdir()
    (device.root / "ARCHIVE").chmod(0o500)
    try:
        run = go(device, settings, factory)
    finally:
        (device.root / "ARCHIVE").chmod(0o700)
    assert (run.status, run.copied, run.archived, run.archive_failed, run.failed) == ("partial", 2, 0, 2, 0)
    rows = recs(session)
    assert all(r.status == "verified" and r.archive_error and r.archive_path is None for r in rows)
    assert {(i.copy_outcome, i.archive_outcome, i.error_code) for i in items(session)} == {
        ("copied", "archive_failed", "archive_error")
    }
    assert session.scalar(select(func.count()).select_from(Job)) == 2
    run = go(device, settings, factory)
    assert (run.status, run.duplicates, run.archived) == ("succeeded", 2, 2)
    assert all(r.status == "archived" and r.archive_error is None for r in recs(session))
    assert (device.root / "REC_FILE/a.mp3").exists() is False


@NOT_ROOT
def test_archive_failure_of_second_copy_leaves_recording(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], session: Session
) -> None:
    put(device, "REC_FILE/a.mp3", b"twice")
    go(device, settings, factory)
    put(device, "REC_FILE/a2.mp3", b"twice")
    (device.root / "ARCHIVE").chmod(0o500)
    try:
        run = go(device, settings, factory)
    finally:
        (device.root / "ARCHIVE").chmod(0o700)
    assert run.status == "partial"
    rec = recs(session)[0]
    assert rec.status == "archived" and rec.archive_error is None


def test_unplug_mid_copy(
    settings: Settings,
    device: DeviceInfo,
    factory: sessionmaker[Session],
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(device, "REC_FILE/a.mp3", b"first")
    put(device, "REC_FILE/b.mp3", b"second")
    real = copying.read_chunks
    calls: list[Path] = []

    def flaky(path: Path):  # noqa: ANN202
        if path.name == "b.mp3":
            calls.append(path)
            if len(calls) == 2:  # hash passed, the copy read fails
                shutil.rmtree(device.root)
                raise OSError(errno.EIO, "I/O error")
        yield from real(path)

    monkeypatch.setattr(copying, "read_chunks", flaky)
    run = go(device, settings, factory)
    assert (run.status, run.error_code, run.copied, run.failed, run.archived) == ("aborted", "device_removed", 1, 1, 1)
    rows = {r.original_name: r for r in recs(session)}
    assert rows["a.mp3"].status == "archived"
    assert rows["b.mp3"].status == "failed" and rows["b.mp3"].error_code == "device_removed"
    assert not [n for n in raw_files(settings) if n.endswith(".tmp")]
    assert [i.error_code for i in items(session)] == [None, "device_removed"]


def test_unplug_during_hash_has_no_recording(
    settings: Settings,
    device: DeviceInfo,
    factory: sessionmaker[Session],
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(device, "REC_FILE/a.mp3", b"x")
    put(device, "REC_FILE/b.mp3", b"y")

    def gone(path: Path):  # noqa: ANN202
        shutil.rmtree(device.root)
        raise OSError(errno.ENOENT, "gone")
        yield b""

    monkeypatch.setattr(copying, "read_chunks", gone)
    run = go(device, settings, factory)
    assert run.status == "aborted" and run.failed == 1 and recs(session) == []
    it = items(session)
    assert len(it) == 1 and it[0].recording_id is None and it[0].error_code == "device_removed"


def test_unreadable_file_before_hashing(
    settings: Settings,
    device: DeviceInfo,
    factory: sessionmaker[Session],
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(device, "REC_FILE/bad.mp3", b"x")
    put(device, "REC_FILE/good.mp3", b"y")
    real = copying.read_chunks

    def picky(path: Path):  # noqa: ANN202
        if path.name == "bad.mp3":
            raise OSError(errno.EIO, "bad sector")
        yield from real(path)

    monkeypatch.setattr(copying, "read_chunks", picky)
    run = go(device, settings, factory)
    assert (run.status, run.failed, run.copied) == ("partial", 1, 1)
    bad = next(i for i in items(session) if i.recording_id is None)
    assert (bad.device_path, bad.copy_outcome, bad.error_code) == ("REC_FILE/bad.mp3", "failed", "io_error")


def test_all_failed_run_status(
    settings: Settings,
    device: DeviceInfo,
    factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(device, "REC_FILE/bad.mp3", b"x")

    def broken(path: Path):  # noqa: ANN202
        raise OSError(errno.EACCES, "denied")
        yield b""

    monkeypatch.setattr(copying, "read_chunks", broken)
    assert go(device, settings, factory).status == "failed"


def test_copy_error_not_device_loss(
    settings: Settings,
    device: DeviceInfo,
    factory: sessionmaker[Session],
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(device, "REC_FILE/a.mp3", b"x")

    def full(s: Path, tmp: Path, final: Path) -> None:
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(copying, "copy_atomic", full)
    run = go(device, settings, factory)
    assert run.status == "failed" and recs(session)[0].error_code == "io_error"


def test_verify_read_error(
    settings: Settings,
    device: DeviceInfo,
    factory: sessionmaker[Session],
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(device, "REC_FILE/a.mp3", b"x")
    real = copying.sha256_file
    n = []

    def second_fails(path: Path) -> tuple[str, int]:
        n.append(path)
        if len(n) == 2:
            raise OSError(errno.EIO, "read")
        return real(path)

    monkeypatch.setattr(copying, "sha256_file", second_fails)
    run = go(device, settings, factory)
    assert run.status == "failed" and recs(session)[0].error_code == "io_error"


def test_concurrent_trigger_rejected(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], session: Session, migrated_engine
) -> None:  # noqa: ANN001
    put(device, "REC_FILE/a.mp3", b"x")
    with migrated_engine.connect() as other:
        assert other.execute(text("SELECT pg_try_advisory_lock(hashtext('TESTDEV'))")).scalar_one() is True
        result = run_transfer(device, trigger=Trigger.cli, settings=settings, session_factory=factory)
        other.execute(text("SELECT pg_advisory_unlock(hashtext('TESTDEV'))"))
    assert result is None
    assert session.scalar(select(func.count()).select_from(TransferRun)) == 0
    assert (device.root / "REC_FILE/a.mp3").exists()
    assert go(device, settings, factory).status == "succeeded"  # the lock was released again


def test_lock_released_after_run(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], migrated_engine
) -> None:  # noqa: ANN001
    go(device, settings, factory)
    with migrated_engine.connect() as other:
        assert other.execute(text("SELECT pg_try_advisory_lock(hashtext('TESTDEV'))")).scalar_one() is True
        other.execute(text("SELECT pg_advisory_unlock(hashtext('TESTDEV'))"))


def test_stale_run_reconciled(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], session: Session
) -> None:
    session.add_all(
        [
            TransferRun(device_label="IC RECORDER", device_id="TESTDEV", trigger="auto", status="running"),
            TransferRun(device_label="other", device_id="OTHER", trigger="auto", status="running"),
        ]
    )
    session.commit()
    run = go(device, settings, factory)
    session.expire_all()
    stale = session.scalars(
        select(TransferRun).where(TransferRun.device_id == "TESTDEV", TransferRun.id != run.id)
    ).one()
    assert (stale.status, stale.error_code) == ("aborted", "stale_run") and stale.ended_at
    other = session.scalars(select(TransferRun).where(TransferRun.device_id == "OTHER")).one()
    assert other.status == "running"
    assert run.status == "succeeded"


def age(path: Path, seconds: float = 3600.0) -> None:
    """Back-date a file's mtime past the sweep threshold."""
    past = __import__("time").time() - seconds
    __import__("os").utime(path, (past, past))


def test_tmp_sweep(settings: Settings, device: DeviceInfo, factory: sessionmaker[Session]) -> None:
    raw = Path(settings.RAW_DATA_DIR)
    raw.mkdir(parents=True)
    (raw / ".abc.tmp").write_bytes(b"x")
    (raw / "other.tmp").write_bytes(b"x")
    age(raw / ".abc.tmp")
    age(raw / "other.tmp")
    # A fresh temp file may belong to a concurrent run for another device: left alone.
    (raw / ".inflight.tmp").write_bytes(b"x")
    go(device, settings, factory)
    assert raw_files(settings) == [".inflight.tmp", ".manifest.lock", "manifest.csv"]


def test_db_error_mid_run(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    put(device, "REC_FILE/a.mp3", b"x")

    def boom(*a: object, **k: object) -> None:
        raise OperationalError("stmt", {}, Exception("connection lost"))

    monkeypatch.setattr(runmod, "enqueue", boom)
    run = go(device, settings, factory)
    assert (run.status, run.error_code) == ("failed", "db_error")


def test_discovery_errors(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(*a: object, **k: object) -> list[object]:
        raise OSError(errno.EACCES, "denied")

    monkeypatch.setattr(runmod, "discover", denied)
    run = go(device, settings, factory)
    assert (run.status, run.error_code) == ("failed", "io_error")

    def gone(*a: object, **k: object) -> list[object]:
        shutil.rmtree(device.root)
        raise OSError(errno.EIO, "gone")

    monkeypatch.setattr(runmod, "discover", gone)
    run = go(device, settings, factory)
    assert (run.status, run.error_code) == ("aborted", "device_removed")


def test_manifest_failure_does_not_fail_run(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    def bad(*a: object, **k: object) -> None:
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(runmod, "write_manifest", bad)
    assert go(device, settings, factory).status == "succeeded"


def test_threaded_second_run_sees_lock(
    settings: Settings, device: DeviceInfo, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second trigger started while the first run is mid-file exits as 'run in progress'."""
    put(device, "REC_FILE/a.mp3", b"x")
    entered, release = threading.Event(), threading.Event()
    real = copying.copy_atomic

    def slow(s: Path, tmp: Path, final: Path) -> None:
        entered.set()
        assert release.wait(10)
        real(s, tmp, final)

    monkeypatch.setattr(copying, "copy_atomic", slow)
    out: list[object] = []
    t = threading.Thread(target=lambda: out.append(go(device, settings, factory)))
    t.start()
    assert entered.wait(10)
    second = run_transfer(device, trigger=Trigger.auto, settings=settings, session_factory=factory)
    release.set()
    t.join(10)
    assert second is None and len(out) == 1


def test_telemetry_jsonl_has_spans(
    telemetry: None, settings: Settings, device: DeviceInfo, factory: sessionmaker[Session]
) -> None:
    import json

    from voiceintake.telemetry import SERVICE_CLI, shutdown_telemetry

    put(device, "REC_FILE/a.mp3", b"traced")
    run = go(device, settings, factory)
    shutdown_telemetry()
    files = list((Path(settings.LOGS_DIR) / "otel").glob(f"{SERVICE_CLI}-*.jsonl"))
    assert files
    lines = [json.loads(line) for f in files for line in f.read_text().splitlines() if line.strip()]
    spans = [r for r in lines if r.get("name", "").startswith("transfer.")]
    names = {s["name"] for s in spans}
    assert {
        "transfer.run",
        "transfer.file",
        "transfer.hash",
        "transfer.copy",
        "transfer.verify",
        "transfer.archive",
    } <= names
    run_span = next(s for s in spans if s["name"] == "transfer.run")
    assert run_span["trace_id"] == run.trace_id
    file_span = next(s for s in spans if s["name"] == "transfer.file")
    assert file_span["parent_span_id"] == run_span["span_id"]
    assert file_span["attributes"]["vi.recording_id"]


def test_copy_atomic_fsyncs_the_destination_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "src.bin"
    src.write_bytes(b"data")
    dest_dir = tmp_path / "dest"
    dest_dir.mkdir()
    synced: list[int] = []
    dir_fds: list[int] = []
    real_open, real_fsync = os.open, os.fsync

    def spy_open(path: str | os.PathLike[str], flags: int, *a: int) -> int:
        fd = real_open(path, flags, *a)
        if Path(path) == dest_dir:
            dir_fds.append(fd)
        return fd

    def spy_fsync(fd: int) -> None:
        synced.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(copying.os, "open", spy_open)
    monkeypatch.setattr(copying.os, "fsync", spy_fsync)
    copying.copy_atomic(src, dest_dir / "t.tmp", dest_dir / "final.bin")
    assert (dest_dir / "final.bin").read_bytes() == b"data"
    assert dir_fds and dir_fds[0] in synced


def test_fsync_dir_tolerates_platforms_that_cannot_sync_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(fd: int) -> None:
        raise OSError(errno.EINVAL, "no")

    monkeypatch.setattr(copying.os, "fsync", refuse)
    copying.fsync_dir(tmp_path)
    copying.fsync_dir(tmp_path / "missing")
