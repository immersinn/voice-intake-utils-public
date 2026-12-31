# SPDX-License-Identifier: AGPL-3.0-or-later
"""`raw-data/manifest.csv`, the off-database copy of the recording-ID to original-name mapping (task 4.5)."""

import csv
import fcntl
import io
import os
import tempfile
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from voiceintake.db.models import Recording

MANIFEST_COLUMNS = ("recording_id", "sha256", "original_name", "device_path", "archive_path", "recorded_at", "origin")
MANIFEST_NAME = "manifest.csv"
# Held (flock) from the database read to the replace, so writers in other processes or containers cannot publish an
# older snapshot after a newer one. It never ends in `.tmp`, so `sweep_tmp` leaves it alone.
LOCK_NAME = ".manifest.lock"


def rows(session: Session) -> list[tuple[str, ...]]:
    """One row per recording, sorted by recording ID; missing values are empty strings."""
    recordings = session.scalars(select(Recording).order_by(Recording.id)).all()
    return [
        (
            str(r.id),
            r.sha256,
            r.original_name,
            r.device_path or "",
            r.archive_path or "",
            r.recorded_at.isoformat() if r.recorded_at else "",
            r.origin,
        )
        for r in recordings
    ]


def render_csv(data: list[tuple[str, ...]]) -> str:
    """The CSV text, names exactly as stored: no spreadsheet-formula escaping (F14, accepted in round 13)."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(MANIFEST_COLUMNS)
    writer.writerows(data)
    return buf.getvalue()


def render_table(data: list[tuple[str, ...]]) -> str:
    table = [MANIFEST_COLUMNS, *data]
    widths = [max(len(row[i]) for row in table) for i in range(len(MANIFEST_COLUMNS))]
    return "\n".join("  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip() for row in table)


def write_manifest(session: Session, raw_dir: Path) -> Path:
    """Rewrite `<raw_dir>/manifest.csv` atomically (temp file, fsync, replace), one writer at a time.

    Callers commit before calling, so the writer that takes the lock last reads every committed recording: overlapping
    runs (a backfill during a transfer) cannot drop each other's rows.
    """
    raw_dir.mkdir(parents=True, exist_ok=True)
    with (raw_dir / LOCK_NAME).open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)  # released when the file closes
        return _replace_manifest(session, raw_dir)


def _replace_manifest(session: Session, raw_dir: Path) -> Path:
    final = raw_dir / MANIFEST_NAME
    # Unique temp name per writer so overlapping runs never truncate each other. It ends in `.tmp`, so `sweep_tmp`
    # (`*.tmp`, 10 min age guard) still cleans up leftovers from a killed writer.
    fd, tmp_name = tempfile.mkstemp(dir=raw_dir, prefix=f".{MANIFEST_NAME}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", newline="") as fh:
            fh.write(render_csv(rows(session)))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, final)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return final
