# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reading the transcript files the pipeline wrote, shared by the tag worker and the API.

The paths stored in `transcripts` are never trusted: a file is only read when it is a regular file inside the
transcripts folder. `inside` is that check; `read_transcript_text` adds the JSON sidecar read and says why it failed,
so the worker can fail or retry its job and the API can show "no excerpt" without either re-implementing the read.
"""

import json
import os
import tempfile
from pathlib import Path

from sqlalchemy.orm import Session

from voiceintake.db.models import Recording, Transcript
from voiceintake.tagging.prompt import transcript_text


class TranscriptFileError(Exception):
    """The transcript JSON sidecar cannot be used. The message is safe for logs and `jobs.last_error`: it never holds
    transcript text."""


class TranscriptFileMissing(TranscriptFileError):
    """No path is stored, or it is not a regular file inside the transcripts folder."""


class TranscriptFileUnreadable(TranscriptFileError):
    """The file could not be read (an OS error, so a later try may work)."""


class TranscriptFileInvalid(TranscriptFileError):
    """The file is not a transcript sidecar: not JSON, or not the expected shape."""


def lock_for_reading(session: Session, transcript: Transcript) -> Transcript:
    """Take `FOR SHARE` on the transcript's recording row, then re-read the transcript, so its paths are the committed
    ones: a re-transcription holds the row `FOR UPDATE` while it moves files, so a reader waits for it (design D3).
    The lock lasts until the session ends or commits. Returns the (refreshed) transcript."""
    session.get_one(Recording, transcript.recording_id, with_for_update={"read": True}, populate_existing=True)
    return session.get_one(Transcript, transcript.id, populate_existing=True)


def inside(root: str | Path, raw: str | None) -> Path | None:
    """The file at `raw` when it is a regular file inside `root`, else None (the stored path is never trusted)."""
    if not raw:
        return None
    path = Path(raw).resolve()
    return path if path.is_relative_to(Path(root).resolve()) and path.is_file() else None


def read_transcript_text(transcripts_dir: str | Path, json_path: str | None) -> str:
    """The transcript's full text from its JSON sidecar, or a `TranscriptFileError` saying why not."""
    path = inside(transcripts_dir, json_path)
    if path is None:
        raise TranscriptFileMissing("the transcript JSON file is missing or outside the transcripts folder")
    try:
        return transcript_text(json.loads(path.read_text(encoding="utf-8")))
    except OSError as exc:
        raise TranscriptFileUnreadable(f"the transcript JSON file is unreadable: {type(exc).__name__}") from exc
    except ValueError, AttributeError, TypeError:
        raise TranscriptFileInvalid("the transcript JSON file is not a valid transcript") from None


def set_front_matter_device_path(md_path: Path, device_path: str | None) -> bool:
    """Make the `device_path` line of the transcript's front matter say `device_path`; True when the file changed.

    Only that one line is replaced: the body and every other field stay byte-for-byte. The write is atomic (a temp file
    in the same folder, fsynced, then renamed over the original). Raises `OSError` (unreadable or unwritable) or
    `ValueError` (no front matter, or no `device_path` line); the message never holds transcript text.
    """
    raw = md_path.read_bytes().decode("utf-8")
    lines = raw.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        raise ValueError("no front matter")
    wanted = "device_path: " + ("null" if device_path is None else json.dumps(device_path, ensure_ascii=False))
    for index, line in enumerate(lines[1:], start=1):
        body = line.rstrip("\r\n")
        if body == "---":
            raise ValueError("no device_path line in the front matter")
        if body.startswith("device_path: "):
            if body == wanted:
                return False
            lines[index] = wanted + line[len(body) :]
            break
    else:
        raise ValueError("unterminated front matter")
    fd, tmp = tempfile.mkstemp(prefix=f".{md_path.name}.", suffix=".tmp", dir=md_path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write("".join(lines).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, md_path.stat().st_mode & 0o7777)
        os.replace(tmp, md_path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True
