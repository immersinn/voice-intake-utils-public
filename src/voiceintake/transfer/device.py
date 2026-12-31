# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recorder access: locate the mount, read its identity, discover audio files (design D3, D9; task 4.1)."""

import logging
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from voiceintake.config import Settings

log = logging.getLogger(__name__)

REC_DIR = "REC_FILE"
_STEM_RE = re.compile(r"^\d{6}_\d{4}$")
_MOUNTINFO = Path("/proc/self/mountinfo")
_LSBLK_TIMEOUT_S = 5


class DeviceNotFoundError(Exception):
    """The recorder (or the given path) is not a mounted recorder volume."""


@dataclass(frozen=True)
class DeviceInfo:
    root: Path
    label: str
    device_id: str


@dataclass(frozen=True)
class DiscoveredFile:
    path: Path
    device_path: str
    source_folder: str
    original_name: str
    recorded_at: datetime | None
    size_bytes: int


def parse_recorded_at(name: str, tz: str) -> datetime | None:
    """`YYMMDD_HHMM` file stem in time zone `tz` as an aware UTC datetime; None when the stem does not match."""
    stem = Path(name).stem
    if not _STEM_RE.match(stem):
        return None
    try:
        local = datetime.strptime(stem, "%y%m%d_%H%M").replace(tzinfo=ZoneInfo(tz))
    except ValueError:
        return None
    return local.astimezone(UTC)


def _unescape_mountinfo(field: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def _mount_source(root: Path) -> str | None:
    """Block device behind the mount at `root`, from `/proc/self/mountinfo`; None when not found."""
    target = str(root.resolve())
    try:
        lines = _MOUNTINFO.read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        left, sep, right = line.partition(" - ")
        fields = left.split()
        if sep and len(fields) >= 5 and _unescape_mountinfo(fields[4]) == target:
            parts = right.split()
            if len(parts) >= 2:
                return _unescape_mountinfo(parts[1])
    return None


def _lsblk_uuid(source: str) -> str | None:
    """Filesystem UUID (the vfat volume serial) of `source` via lsblk; None when unavailable."""
    out = subprocess.run(  # noqa: S603 -- fixed argv, source comes from /proc/self/mountinfo, no shell
        ["lsblk", "-no", "UUID", source],  # noqa: S607 -- lsblk is resolved from PATH on purpose
        capture_output=True,
        text=True,
        timeout=_LSBLK_TIMEOUT_S,
        check=True,
    ).stdout
    for line in out.splitlines():
        if line.strip():
            return line.strip()
    return None


def read_device_id(root: Path) -> str:
    """vfat volume serial of the mount at `root`; any failure falls back to the mount's label (its directory name)."""
    try:
        source = _mount_source(root)
        if source:
            serial = _lsblk_uuid(source)
            if serial:
                return serial
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("device serial unavailable, using the label as device_id: %s", exc)
    return root.name


def open_device(path: Path, settings: Settings) -> DeviceInfo:
    """Explicit `--device PATH`; it must contain `REC_FILE/`, a real folder (a symlink could lead off the recorder)."""
    if (path / REC_DIR).is_symlink():
        raise DeviceNotFoundError(f"{path} does not look like the recorder: {REC_DIR}/ is a symlink")
    if not (path / REC_DIR).is_dir():
        raise DeviceNotFoundError(f"{path} does not look like the recorder: no {REC_DIR}/ folder")
    return DeviceInfo(root=path, label=path.name, device_id=read_device_id(path))


def locate_device(settings: Settings) -> DeviceInfo | None:
    """The recorder mounted as `DEVICE_LABEL` under `DEVICE_MOUNT_ROOT`, or None."""
    root = Path(settings.DEVICE_MOUNT_ROOT) / settings.DEVICE_LABEL
    if not (root / REC_DIR).is_dir():
        return None
    return open_device(root, settings)


def discover(device: DeviceInfo, settings: Settings) -> list[DiscoveredFile]:
    """Audio files under `REC_FILE/` at any depth, minus excluded folders; sorted by device path."""
    extensions = {f".{e}" for e in settings.audio_extensions}
    excluded = {name.casefold() for name in settings.exclude_folders}
    top = device.root / REC_DIR
    found: list[DiscoveredFile] = []
    for dirpath, dirnames, filenames in os.walk(top, onerror=_raise):
        dirnames[:] = sorted(d for d in dirnames if d.casefold() not in excluded)
        folder = Path(dirpath)
        for name in sorted(filenames):
            path = folder / name
            if path.suffix.lower() not in extensions:
                continue
            if path.is_symlink() or not path.is_file():
                log.warning("skipping %s: not a regular file (symlink or special file)", name)
                continue
            found.append(
                DiscoveredFile(
                    path=path,
                    device_path=path.relative_to(device.root).as_posix(),
                    source_folder=folder.name,
                    original_name=name,
                    recorded_at=parse_recorded_at(name, settings.TZ),
                    size_bytes=path.stat().st_size,
                )
            )
    found.sort(key=lambda f: f.device_path)
    return found


def _raise(exc: OSError) -> None:
    raise exc
