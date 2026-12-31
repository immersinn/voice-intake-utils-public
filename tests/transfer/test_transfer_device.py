# SPDX-License-Identifier: AGPL-3.0-or-later
"""Device module: parse, device id, discovery (tasks 4.1, 4.7)."""

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from transfer_helpers import put

from voiceintake.config import Settings
from voiceintake.transfer import device as dev
from voiceintake.transfer.device import DeviceInfo, DeviceNotFoundError, discover, locate_device, open_device


def test_parse_recorded_at() -> None:
    got = dev.parse_recorded_at("261109_1647.mp3", "America/New_York")
    assert got == datetime(2026, 11, 9, 21, 47, tzinfo=UTC)
    assert dev.parse_recorded_at("memo.mp3", "UTC") is None
    assert dev.parse_recorded_at("x261109_1647.mp3", "UTC") is None
    assert dev.parse_recorded_at("261399_2599.mp3", "UTC") is None


def test_read_device_id_serial(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(dev, "_mount_source", lambda root: "/dev/sdb1")
    monkeypatch.setattr(dev, "_lsblk_uuid", lambda source: "ABCD-1234")
    assert dev.read_device_id(tmp_path / "IC RECORDER") == "ABCD-1234"


@pytest.mark.parametrize("source", [None, "/dev/sdb1"])
def test_read_device_id_falls_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source: str | None) -> None:
    monkeypatch.setattr(dev, "_mount_source", lambda root: source)
    monkeypatch.setattr(dev, "_lsblk_uuid", lambda s: None)
    assert dev.read_device_id(tmp_path / "IC RECORDER") == "IC RECORDER"


def test_read_device_id_lsblk_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def boom(source: str) -> str:
        raise subprocess.TimeoutExpired("lsblk", 5)

    monkeypatch.setattr(dev, "_mount_source", lambda root: "/dev/sdb1")
    monkeypatch.setattr(dev, "_lsblk_uuid", boom)
    assert dev.read_device_id(tmp_path / "X") == "X"


def test_mount_source_parses_mountinfo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    mnt = tmp_path / "IC RECORDER"
    mnt.mkdir()
    escaped = str(mnt).replace(" ", "\\040")
    info = tmp_path / "mountinfo"
    info.write_text(f"1 0 8:1 / /other rw - ext4 /dev/sda1 rw\ngarbage\n2 1 8:17 / {escaped} rw - vfat /dev/sdb1 rw\n")
    monkeypatch.setattr(dev, "_MOUNTINFO", info)
    assert dev._mount_source(mnt) == "/dev/sdb1"
    assert dev._mount_source(tmp_path / "nope") is None
    info.write_text(f"2 1 8:17 / {escaped} rw - vfat\n")
    assert dev._mount_source(mnt) is None
    monkeypatch.setattr(dev, "_MOUNTINFO", tmp_path / "missing")
    assert dev._mount_source(mnt) is None


def test_lsblk_uuid(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        assert kw["timeout"] == 5
        return subprocess.CompletedProcess(argv, 0, stdout="\n  AAAA-0001 \nother\n")

    monkeypatch.setattr(dev.subprocess, "run", fake)
    assert dev._lsblk_uuid("/dev/sdb1") == "AAAA-0001"
    monkeypatch.setattr(dev.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout="\n"))
    assert dev._lsblk_uuid("/dev/sdb1") is None


def test_a_symlinked_rec_file_is_not_a_recorder(settings: Settings, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "IC RECORDER").mkdir()
    (tmp_path / "IC RECORDER" / "REC_FILE").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(DeviceNotFoundError, match="is a symlink"):
        open_device(tmp_path / "IC RECORDER", settings)


def test_open_and_locate(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dev, "read_device_id", lambda root: "SER")
    with pytest.raises(DeviceNotFoundError):
        open_device(tmp_path, settings)
    mount_root = tmp_path / "media"
    (mount_root / "IC RECORDER" / "REC_FILE").mkdir(parents=True)
    monkeypatch.setenv("DEVICE_MOUNT_ROOT", str(mount_root))
    s = Settings()
    info = locate_device(s)
    assert info == DeviceInfo(mount_root / "IC RECORDER", "IC RECORDER", "SER")
    monkeypatch.setenv("DEVICE_LABEL", "OTHER")
    assert locate_device(Settings()) is None


def test_discover_multiple_folders_and_exclusions(settings: Settings, device: DeviceInfo) -> None:
    put(device, "REC_FILE/FOLDER01/a.mp3", b"a")
    put(device, "REC_FILE/ThoughtsAndSuch/261109_1647.MP3", b"b")
    put(device, "REC_FILE/ThoughtsAndSuch/deep/er/c.wav", b"c")
    put(device, "REC_FILE/RADIO01/r.mp3", b"r")
    put(device, "REC_FILE/ThoughtsAndSuch/RADIO01/r2.mp3", b"r")
    put(device, "REC_FILE/notes.txt", b"t")
    put(device, "ARCHIVE/x.mp3", b"x")
    put(device, "MUSIC/m.mp3", b"m")
    put(device, ".Trash-1000/t.mp3", b"t")
    found = discover(device, settings)
    assert [f.device_path for f in found] == [
        "REC_FILE/FOLDER01/a.mp3",
        "REC_FILE/ThoughtsAndSuch/261109_1647.MP3",
        "REC_FILE/ThoughtsAndSuch/deep/er/c.wav",
    ]
    assert [f.source_folder for f in found] == ["FOLDER01", "ThoughtsAndSuch", "er"]
    assert found[1].recorded_at is not None and found[0].recorded_at is None
    assert found[0].size_bytes == 1


def test_discover_without_excluded_folder_is_quiet(
    settings: Settings, device: DeviceInfo, caplog: pytest.LogCaptureFixture
) -> None:
    put(device, "REC_FILE/a.mp3", b"a")
    with caplog.at_level("DEBUG"):
        assert len(discover(device, settings)) == 1
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]


def test_discover_skips_symlinks_and_special_files(
    settings: Settings, device: DeviceInfo, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    put(device, "REC_FILE/real.mp3", b"a")
    target = tmp_path / "outside.mp3"
    target.write_bytes(b"secret")
    (device.root / "REC_FILE" / "link.mp3").symlink_to(target)
    (device.root / "REC_FILE" / "dangling.wav").symlink_to(tmp_path / "nowhere")
    with caplog.at_level("WARNING"):
        found = discover(device, settings)
    assert [f.device_path for f in found] == ["REC_FILE/real.mp3"]
    warned = " ".join(r.getMessage() for r in caplog.records if r.levelname == "WARNING")
    assert "link.mp3" in warned and "dangling.wav" in warned
    assert str(target) not in warned
