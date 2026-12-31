# SPDX-License-Identifier: AGPL-3.0-or-later
"""Backfill, manifest, archive-map and the CLI commands (tasks 4.5, 4.6)."""

import hashlib
import os
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from transfer_helpers import go, put
from typer.testing import CliRunner

from voiceintake.cli import app
from voiceintake.config import Settings
from voiceintake.db.models import Job, Recording, Transcript
from voiceintake.transfer import commands as cmds
from voiceintake.transfer.backfill import BACKFILL_REASON, run_backfill
from voiceintake.transfer.device import DeviceInfo
from voiceintake.transfer.manifest import MANIFEST_COLUMNS, rows

runner = CliRunner()


def make_raw(settings: Settings, directory: Path | None = None) -> Path:
    d = directory or Path(settings.RAW_DATA_DIR)
    d.mkdir(parents=True, exist_ok=True)
    (d / "261109_1647.mp3").write_bytes(b"alpha")
    (d / "b.mp3").write_bytes(b"beta")
    (d / "c.WAV").write_bytes(b"gamma")
    (d / "notes.txt").write_text("skip me")
    (d / ".gitkeep").write_text("")
    return d


def test_backfill_in_place_with_transcript_and_idempotence(
    settings: Settings, factory: sessionmaker[Session], session: Session
) -> None:
    raw = make_raw(settings)
    tdir = Path(settings.TRANSCRIPTS_DIR)
    tdir.mkdir()
    (tdir / "261109_1647.md").write_text("old transcript")
    result = run_backfill(raw, settings=settings, session_factory=factory)
    assert (result.registered, result.skipped, result.transcripts_imported) == (3, 0, 1)
    session.expire_all()
    recs = list(session.scalars(select(Recording)))
    assert len(recs) == 3
    by = {r.original_name: r for r in recs}
    for r in recs:
        assert (r.status, r.origin, r.device_path, r.archive_path, r.source_folder) == (
            "verified",
            "backfill",
            None,
            None,
            None,
        )
        assert r.pulled_at and r.verified_at
        assert Path(r.raw_path).parent == raw and Path(r.raw_path).is_file()
    assert by["261109_1647.mp3"].recorded_at is not None and by["b.mp3"].recorded_at is None
    assert by["c.WAV"].raw_path.endswith(".wav")
    assert sorted(p.name for p in raw.iterdir()) == sorted(
        [".gitkeep", ".manifest.lock", "notes.txt", "manifest.csv", *[Path(r.raw_path).name for r in recs]]
    )
    t = session.scalars(select(Transcript)).one()
    rid = by["261109_1647.mp3"].id
    assert (t.recording_id, t.version, t.status, t.engine, t.model_name, t.model_version) == (
        rid, 1, "superseded", "faster-whisper", "small.en", None,
    )  # fmt: skip
    assert t.supersede_reason == BACKFILL_REASON == "imported by backfill: faster-whisper small.en"
    assert Path(t.md_path or "") == tdir / "_superseded" / f"{rid}.v1.md"
    assert (tdir / "_superseded" / f"{rid}.v1.md").read_text() == "old transcript"
    assert not (tdir / "261109_1647.md").exists()
    assert session.scalar(select(func.count()).select_from(Job).where(Job.kind == "transcribe")) == 3
    manifest = (raw / "manifest.csv").read_text().splitlines()
    assert len(manifest) == 4
    before = sorted(p.name for p in raw.iterdir())
    again = run_backfill(raw, settings=settings, session_factory=factory)
    assert (again.registered, again.skipped) == (0, 3)
    assert sorted(p.name for p in raw.iterdir()) == before
    assert session.scalar(select(func.count()).select_from(Recording)) == 3


def test_backfill_from_other_directory(
    settings: Settings, factory: sessionmaker[Session], session: Session, tmp_path: Path
) -> None:
    src = make_raw(settings, tmp_path / "incoming")
    result = run_backfill(src, settings=settings, session_factory=factory)
    assert result.registered == 3
    assert not (src / "b.mp3").exists() and (src / "notes.txt").exists()
    for r in session.scalars(select(Recording)):
        assert Path(r.raw_path).parent == Path(settings.RAW_DATA_DIR) and Path(r.raw_path).is_file()


def test_backfilled_hash_matches_device_file(
    settings: Settings, factory: sessionmaker[Session], session: Session, device: DeviceInfo
) -> None:
    make_raw(settings)
    run_backfill(Path(settings.RAW_DATA_DIR), settings=settings, session_factory=factory)
    put(device, "REC_FILE/F/b.mp3", b"beta")
    run = go(device, settings, factory)
    assert (run.copied, run.duplicates) == (0, 1)
    rec = session.scalars(select(Recording).where(Recording.original_name == "b.mp3")).one()
    session.refresh(rec)
    assert rec.status == "archived" and rec.device_path == "REC_FILE/F/b.mp3" and rec.origin == "backfill"
    assert rec.sha256 == hashlib.sha256(b"beta").hexdigest()


def test_manifest_and_archive_map(
    settings: Settings, factory: sessionmaker[Session], session: Session, device: DeviceInfo
) -> None:
    put(device, 'REC_FILE/a, "q".mp3', b"comma")
    put(device, "REC_FILE/261109_1647.mp3", b"stamped")
    go(device, settings, factory)
    manifest = Path(settings.RAW_DATA_DIR) / "manifest.csv"
    text = manifest.read_text()
    assert text.splitlines()[0] == ",".join(MANIFEST_COLUMNS)
    data = rows(session)
    assert [r[0] for r in data] == sorted(r[0] for r in data)
    assert 'a, ""q"".mp3' in text
    stamped = next(r for r in data if r[2] == "261109_1647.mp3")
    assert (
        stamped[3] == "REC_FILE/261109_1647.mp3" and stamped[4].startswith("ARCHIVE/") and stamped[5].endswith("+00:00")
    )
    csv_out = runner.invoke(app, ["archive-map", "--csv"])
    assert csv_out.exit_code == 0 and csv_out.stdout == text
    table = runner.invoke(app, ["archive-map"])
    assert table.exit_code == 0
    lines = table.stdout.splitlines()
    assert lines[0].split() == list(MANIFEST_COLUMNS) and len(lines) == 3
    assert not (Path(settings.RAW_DATA_DIR) / ".manifest.csv.tmp").exists() and not list(
        Path(settings.RAW_DATA_DIR).glob(".manifest.*.tmp")
    )


def test_cli_transfer_exit_codes(settings: Settings, device: DeviceInfo, session: Session) -> None:
    put(device, "REC_FILE/a.mp3", b"cli")
    ok = runner.invoke(app, ["transfer", "--device", str(device.root), "--trigger", "auto"])
    assert ok.exit_code == 0, ok.output
    assert "succeeded" in ok.output and "copied=1" in ok.output and "archived=1" in ok.output
    assert session.scalar(select(func.count()).select_from(Recording)) == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_cli_transfer_partial_exit_2(settings: Settings, device: DeviceInfo) -> None:
    put(device, "REC_FILE/a.mp3", b"cli")
    (device.root / "ARCHIVE").mkdir()
    (device.root / "ARCHIVE").chmod(0o500)
    try:
        result = runner.invoke(app, ["transfer", "--device", str(device.root)])
    finally:
        (device.root / "ARCHIVE").chmod(0o700)
    assert result.exit_code == 2 and "partial" in result.output and "archive_failed=1" in result.output


def test_cli_transfer_failed_exit_1(settings: Settings, device: DeviceInfo, monkeypatch: pytest.MonkeyPatch) -> None:
    put(device, "REC_FILE/a.mp3", b"cli")

    def denied(*a: object, **k: object) -> list[object]:
        raise OSError(13, "denied")

    monkeypatch.setattr("voiceintake.transfer.run.discover", denied)
    result = runner.invoke(app, ["transfer", "--device", str(device.root)])
    assert result.exit_code == 1 and "failed" in result.output


def test_cli_transfer_in_progress(settings: Settings, device: DeviceInfo, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cmds, "run_transfer", lambda *a, **k: None)
    result = runner.invoke(app, ["transfer", "--device", str(device.root)])
    assert result.exit_code == 0 and "run in progress" in result.output


def test_cli_transfer_device_errors(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing = runner.invoke(app, ["transfer", "--device", str(tmp_path / "nothing")])
    assert missing.exit_code == 1 and "REC_FILE" in missing.output
    monkeypatch.setenv("DEVICE_MOUNT_ROOT", str(tmp_path / "media"))
    from voiceintake.config import get_settings

    get_settings.cache_clear()
    auto = runner.invoke(app, ["transfer"])
    assert auto.exit_code == 1 and "not found" in auto.output


def test_cli_transfer_located_device(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session: Session
) -> None:
    from voiceintake.config import get_settings

    root = tmp_path / "media" / "IC RECORDER"
    (root / "REC_FILE").mkdir(parents=True)
    (root / "REC_FILE" / "a.mp3").write_bytes(b"auto")
    monkeypatch.setenv("DEVICE_MOUNT_ROOT", str(tmp_path / "media"))
    get_settings.cache_clear()
    result = runner.invoke(app, ["transfer"])
    assert result.exit_code == 0 and "copied=1" in result.output


def test_cli_db_unreachable(
    settings: Settings, device: DeviceInfo, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from voiceintake.config import get_settings

    put(device, "REC_FILE/a.mp3", b"x")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:1/none?connect_timeout=1")
    get_settings.cache_clear()
    for argv in (["transfer", "--device", str(device.root)], ["archive-map"]):
        result = runner.invoke(app, argv)
        assert result.exit_code == 1 and "db_error" in result.output
    assert (device.root / "REC_FILE/a.mp3").exists()
    assert not Path(settings.RAW_DATA_DIR).exists()


def test_cli_transfer_db_error_at_lock(settings: Settings, device: DeviceInfo, monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlalchemy.exc import OperationalError

    def boom(*a: object, **k: object) -> None:
        raise OperationalError("s", {}, Exception("down"))

    monkeypatch.setattr(cmds, "run_transfer", boom)
    result = runner.invoke(app, ["transfer", "--device", str(device.root)])
    assert result.exit_code == 1 and "db_error" in result.output


def test_cli_backfill(settings: Settings, session: Session) -> None:
    make_raw(settings)
    result = runner.invoke(app, ["backfill", settings.RAW_DATA_DIR])
    assert result.exit_code == 0, result.output
    assert "registered=3 skipped=0 transcripts_imported=0" in result.output
    again = runner.invoke(app, ["backfill", settings.RAW_DATA_DIR])
    assert "registered=0 skipped=3" in again.output
    bad = runner.invoke(app, ["backfill", "/nonexistent-dir-xyz"])
    assert bad.exit_code == 1


def test_backfill_puts_files_back_when_the_commit_fails(
    settings: Settings, factory: sessionmaker[Session], session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = make_raw(settings)
    tdir = Path(settings.TRANSCRIPTS_DIR)
    tdir.mkdir()
    (tdir / "261109_1647.md").write_text("old transcript")
    before = sorted(p.name for p in raw.iterdir())

    def boom(*a: object, **k: object) -> None:
        raise RuntimeError("enqueue failed")

    monkeypatch.setattr("voiceintake.transfer.backfill.enqueue", boom)
    with pytest.raises(RuntimeError):
        run_backfill(raw, settings=settings, session_factory=factory)
    # Audio and transcript are back under their original names; nothing was registered.
    assert sorted(p.name for p in raw.iterdir()) == before
    assert (tdir / "261109_1647.md").read_text() == "old transcript"
    assert not list((tdir / "_superseded").glob("*.md"))
    session.expire_all()
    assert session.scalar(select(func.count()).select_from(Recording)) == 0


def test_backfill_invalid_tz_fails_before_any_file_is_moved(
    settings: Settings, factory: sessionmaker[Session], session: Session
) -> None:
    # parse_recorded_at does not swallow unknown zones (ZoneInfoNotFoundError); it now raises before the first move.
    raw = make_raw(settings)
    before = sorted(p.name for p in raw.iterdir())
    settings.TZ = "Not/AZone"
    with pytest.raises(KeyError):
        run_backfill(raw, settings=settings, session_factory=factory)
    assert sorted(p.name for p in raw.iterdir()) == before
    session.expire_all()
    assert session.scalar(select(func.count()).select_from(Recording)) == 0


def test_backfill_restores_names_when_flush_fails_after_the_move(
    settings: Settings, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = make_raw(settings)
    before = sorted(p.name for p in raw.iterdir())

    def boom(self: Session, *a: object, **k: object) -> None:
        raise RuntimeError("flush failed")

    monkeypatch.setattr(Session, "flush", boom)
    with pytest.raises(RuntimeError):
        run_backfill(raw, settings=settings, session_factory=factory)
    assert sorted(p.name for p in raw.iterdir()) == before


def test_write_manifest_uses_unique_temp_and_cleans_up(
    settings: Settings, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from voiceintake.transfer import manifest as manifest_mod

    raw = Path(settings.RAW_DATA_DIR)
    raw.mkdir(parents=True, exist_ok=True)
    seen: list[str] = []
    real_replace = os.replace

    def spy(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        seen.append(Path(src).name)
        real_replace(src, dst)

    monkeypatch.setattr(manifest_mod.os, "replace", spy)
    manifest_mod.write_manifest(session, raw)
    manifest_mod.write_manifest(session, raw)
    assert len(set(seen)) == 2 and all(n.startswith(".manifest.csv.") and n.endswith(".tmp") for n in seen)

    def fail(*a: object, **k: object) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(manifest_mod.os, "replace", fail)
    with pytest.raises(OSError):
        manifest_mod.write_manifest(session, raw)
    assert not list(raw.glob("*.tmp"))
