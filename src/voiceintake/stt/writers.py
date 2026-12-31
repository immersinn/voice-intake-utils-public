# SPDX-License-Identifier: AGPL-3.0-or-later
"""Transcript files: `<recording_id>.md` (front matter plus timestamped lines) and a `.json` sidecar."""

import json
import os
import tempfile
import uuid
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

from voiceintake.stt.engine import TranscriptionResult, TranscriptMeta

FRONT_MATTER_KEYS = (
    "recording_id",
    "original_name",
    "device_path",
    "recorded_at",
    "duration_s",
    "engine",
    "model",
    "model_version",
    "language",
    "created_at",
)


def format_timestamp(seconds: float) -> str:
    total = int(max(seconds, 0))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"[{hours}:{minutes:02d}:{secs:02d}]" if hours else f"[{minutes:02d}:{secs:02d}]"


def _scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, datetime):
        return json.dumps(value.isoformat())
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return json.dumps(value)
    return json.dumps(str(value), ensure_ascii=False)


def render_markdown(meta: TranscriptMeta, result: TranscriptionResult) -> str:
    values = {k: getattr(meta, k) for k in FRONT_MATTER_KEYS}
    lines = ["---", *(f"{key}: {_scalar(values[key])}" for key in FRONT_MATTER_KEYS), "---", ""]
    lines.append(f"# {meta.original_name}".replace("\n", " "))
    lines.append("")
    # one line per segment: collapse any line breaks the engine returns so every line keeps its timestamp
    lines.extend(f"{format_timestamp(seg.start)} {' '.join(seg.text.split())}" for seg in result.segments)
    return "\n".join(lines) + "\n"


def parse_front_matter(text: str) -> dict[str, Any]:
    """Parse the front matter written by `render_markdown` (one `key: <JSON value>` per line)."""
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        raise ValueError("no front matter")
    out: dict[str, Any] = {}
    for line in lines[1:]:
        if line == "---":
            return out
        key, _, raw = line.partition(": ")
        out[key] = json.loads(raw)
    raise ValueError("unterminated front matter")


def render_json(meta: TranscriptMeta, result: TranscriptionResult) -> str:
    payload = {
        "recording_id": str(meta.recording_id),
        "engine": meta.engine,
        "model": meta.model,
        "model_version": meta.model_version,
        "language": result.language,
        "duration_s": result.duration_s,
        "segments": [
            {
                "start": seg.start,
                "end": seg.end,
                "text": seg.text,
                "words": [{"start": w.start, "end": w.end, "text": w.text} for w in seg.words],
            }
            for seg in result.segments
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _stage(path: Path, content: str) -> Path:
    """Write `content` to a temp file next to `path`, ready for an atomic `os.replace`."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return Path(tmp)


def _backup(path: Path) -> Path | None:
    """Hard-link an existing `path` to a hidden temp name, so a failed publish can put it back; None if absent."""
    backup = path.with_name(f".{path.name}.{uuid.uuid4().hex}.bak.tmp")
    try:
        os.link(path, backup)
    except FileNotFoundError:
        return None
    return backup


def transcript_paths(directory: Path, recording_id: uuid.UUID) -> tuple[Path, Path]:
    """Where `write_transcript` publishes a recording's transcript: (`<id>.md`, `<id>.json`) in `directory`."""
    directory = Path(directory)
    return directory / f"{recording_id}.md", directory / f"{recording_id}.json"


def write_transcript(directory: Path, meta: TranscriptMeta, result: TranscriptionResult) -> tuple[Path, Path]:
    """Write both files or neither: when publishing the second fails, the first is rolled back to what was there."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    md_path, json_path = transcript_paths(directory, meta.recording_id)
    staged: list[tuple[Path, Path]] = []
    backups: dict[Path, Path | None] = {}
    published: list[Path] = []
    try:
        staged.append((_stage(json_path, render_json(meta, result)), json_path))
        staged.append((_stage(md_path, render_markdown(meta, result)), md_path))
        for tmp, path in staged:
            backups[path] = _backup(path)
            os.replace(tmp, path)
            published.append(path)
    except BaseException:
        for path in published:  # restore what this call replaced, or remove what it added
            backup = backups.pop(path)
            with suppress(OSError):
                if backup is None:
                    path.unlink(missing_ok=True)
                else:
                    os.replace(backup, path)
        for leftover in [*backups.values(), *(tmp for tmp, _ in staged)]:
            if leftover is not None:
                leftover.unlink(missing_ok=True)
        raise
    for backup in backups.values():
        if backup is not None:
            backup.unlink(missing_ok=True)
    return md_path, json_path
