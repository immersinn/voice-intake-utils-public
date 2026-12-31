# SPDX-License-Identifier: AGPL-3.0-or-later
"""The run manifest `comparisons/<run_id>/run.json` (spec "Run manifest", design D6): atomic writes, resume checks.

The manifest holds ids, hashes, counts, codes and exception type names, never transcript text (ADR-0016).
"""

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

PENDING = "pending"
RUNNING = "running"
DONE = "done"
FAILED = "failed"


def write_text_atomic(path: Path, text: str) -> None:
    """Write `text` to a temp file in the same folder, then rename it over `path`."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:  # the bytes are the text, on every platform
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_json_atomic(path: Path, data: Any, *, ensure_ascii: bool = True) -> None:
    """Write `data` as JSON to a temp file in the same folder, then rename it over `path`."""
    write_text_atomic(path, json.dumps(data, indent=2, ensure_ascii=ensure_ascii) + "\n")


def jsonl_lines(text: str) -> list[str]:
    """The lines of a JSONL file, split on `\\n` only (a trailing newline adds no item).

    `str.splitlines()` also splits on U+2028, U+2029 and U+0085 (and other separators), which
    `json.dumps(ensure_ascii=False)` writes raw inside a string, so it would cut a record that holds one.
    """
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def text_lines(text: str) -> list[str]:
    """The lines of a text file with their endings kept: split after `\\n` or a lone `\\r` (`\\r\\n` is one ending),
    not on the other separators `str.splitlines()` knows."""
    return re.findall(r"[^\r\n]*(?:\r\n|\n|\r)|[^\r\n]+", text)


def read_manifest(path: Path) -> dict[str, Any] | None:
    """The manifest, or None when absent. Raises ValueError when the file is not a JSON object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise ValueError("run.json is not a JSON object")
    return data


def has_pair_statuses(manifest: dict[str, Any]) -> bool:
    pairs = manifest.get("pairs")
    return isinstance(pairs, dict) and any(isinstance(per_model, dict) and per_model for per_model in pairs.values())


def changed_models(manifest: dict[str, Any], entries: list[dict[str, Any]]) -> list[str]:
    """Keys of `entries` whose revision, decoding parameters or library versions differ from the manifest's record.

    A model the manifest does not list is new and not a change.
    """
    recorded = {m.get("key"): m for m in manifest.get("models", []) if isinstance(m, dict)}
    changed = []
    for entry in entries:
        old = recorded.get(entry["key"])
        if old is None:
            continue
        if any(old.get(field) != entry[field] for field in ("revision", "decoding", "library_versions")):
            changed.append(entry["key"])
    return changed


def new_pair() -> dict[str, Any]:
    return {
        "status": PENDING,
        "error_code": None,
        "error_message": None,
        "processing_s": None,
        "audio_s": None,
        "rtf": None,
        "peak_rss_mb": None,
        "truncated_cuts": [],
    }
