# SPDX-License-Identifier: AGPL-3.0-or-later
"""Move transferred files into the flat `ARCHIVE/` folder on the device; never delete (design D9, D10c; task 4.3)."""

import os
import uuid
from contextlib import suppress
from pathlib import Path

ARCHIVE_DIR = "ARCHIVE"


def _fsync_dir(path: Path) -> None:
    with suppress(OSError):  # not every filesystem supports fsync on a directory
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def archive_name(archive_dir: Path, recording_id: uuid.UUID, ext: str, *, duplicate: bool) -> str:
    """First free `<id>.<ext>` (or `<id>__dup<N>.<ext>`, N from 1, when `duplicate` or the plain name is taken)."""
    n = 1 if duplicate else 0
    while True:
        name = f"{recording_id}.{ext}" if n == 0 else f"{recording_id}__dup{n}.{ext}"
        if not (archive_dir / name).exists():
            return name
        n += 1


def archive_file(src: Path, device_root: Path, recording_id: uuid.UUID, ext: str, *, duplicate: bool) -> str:
    """Rename `src` into `ARCHIVE/` and sync; returns the device-root-relative archive path."""
    archive_dir = device_root / ARCHIVE_DIR
    archive_dir.mkdir(exist_ok=True)
    name = archive_name(archive_dir, recording_id, ext, duplicate=duplicate)
    os.rename(src, archive_dir / name)
    _fsync_dir(archive_dir)
    _fsync_dir(src.parent)
    return f"{ARCHIVE_DIR}/{name}"
