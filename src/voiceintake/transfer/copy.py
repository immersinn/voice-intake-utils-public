# SPDX-License-Identifier: AGPL-3.0-or-later
"""Streaming hash and crash-safe copy into `raw-data/` (design D9, D10; task 4.2)."""

import errno
import hashlib
import os
import time
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

from voiceintake.db.enums import ErrorCode

CHUNK_BYTES = 1024 * 1024
DEVICE_LOSS_ERRNOS = frozenset({errno.EIO, errno.ENOENT, errno.ENXIO, errno.ENODEV, errno.ESTALE})


def read_chunks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK_BYTES):
            yield chunk


def sha256_file(path: Path) -> tuple[str, int]:
    """Stream-hash `path`; returns the hex digest and the number of bytes read."""
    digest = hashlib.sha256()
    size = 0
    for chunk in read_chunks(path):
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def fsync_dir(directory: Path) -> None:
    """fsync `directory` so a rename into it survives a crash; a no-op where directories cannot be opened or synced."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:  # e.g. platforms that cannot open a directory
        return
    try:
        with suppress(OSError):  # some platforms/filesystems refuse fsync on a directory; the rename already happened
            os.fsync(fd)
    finally:
        os.close(fd)


def copy_atomic(src: Path, tmp: Path, final: Path) -> None:
    """Copy `src` to `tmp` with fsync, then rename to `final`. Removes `tmp` when anything fails."""
    try:
        with tmp.open("wb") as out:
            for chunk in read_chunks(src):
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, final)
        fsync_dir(final.parent)
    except BaseException:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def classify_oserror(exc: OSError, device_root: Path) -> ErrorCode:
    """`device_removed` when the error looks like device loss and the device root is gone, else `io_error`."""
    if exc.errno in DEVICE_LOSS_ERRNOS and not device_root.is_dir():
        return ErrorCode.device_removed
    return ErrorCode.io_error


TMP_MIN_AGE_S = 600.0


def sweep_tmp(raw_dir: Path, *, min_age_s: float = TMP_MIN_AGE_S) -> int:
    """Delete leftover `*.tmp` files (including hidden ones) in `raw_dir` older than `min_age_s`; returns how many.

    The age guard keeps a run for one device from deleting the in-flight temp file of a concurrent run for another
    device (the advisory lock is per device).
    """
    removed = 0
    cutoff = time.time() - min_age_s
    for path in raw_dir.glob("*.tmp"):
        if path.is_file() and path.stat().st_mtime <= cutoff:
            path.unlink()
            removed += 1
    return removed
