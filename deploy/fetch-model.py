#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fetch the pinned speech model into a folder, checking every file's size and sha256 (design rows 19, 36).

Used by the `model` stage of deploy/py.Dockerfile and by the slow-test cache. Reads a pin list (deploy/model-pins.json):
the Hugging Face repo and commit, the files with their size and sha256, and the VAD file with its own URL. Every file
goes into a fresh temporary folder beside DEST; a file whose byte count differs from its pin is refused before it is
hashed; the marker `.complete` (the commit and a newline) is written last, and only then does the folder replace DEST.
Any failure removes the temporary folder and leaves no marker. Exit 0 on success (or when DEST already holds the
pinned commit), 1 on a failed fetch, 2 on bad pins or arguments. Stdlib only.
Usage: python3 -I deploy/fetch-model.py --pins deploy/model-pins.json --dest DIR
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO

MARKER = ".complete"
CHUNK = 1024 * 1024
TIMEOUT_SECONDS = 60
HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")

Opener = Callable[[str], BinaryIO]


class PinError(Exception):
    """The pin list is not usable (exit 2)."""


class FetchError(Exception):
    """A file could not be fetched or did not match its pin (exit 1)."""


def default_opener(url: str) -> BinaryIO:
    """Open a URL for streaming; urllib follows the CDN's redirects."""
    return urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS)  # noqa: S310 -- https only, checked in validate_pins


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _check_name(name: Any) -> None:
    if (
        not isinstance(name, str)
        or name in ("", ".", "..")
        or name.startswith(".")
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or Path(name).name != name
    ):
        raise PinError(f"unsafe file name in pins: {name!r}")


def _check_entry(entry: Any, label: str) -> None:
    if not isinstance(entry, dict):
        raise PinError(f"{label}: not an object")
    _check_name(entry.get("name"))
    size = entry.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise PinError(f"{entry['name']}: size must be a positive integer")
    sha = entry.get("sha256")
    if not isinstance(sha, str) or not HEX64.fullmatch(sha):
        raise PinError(f"{entry['name']}: sha256 must be 64 lowercase hex characters")


def validate_pins(pins: Any) -> list[tuple[str, dict[str, Any]]]:
    """Check the pin list; return (url, entry) for every file to fetch. Raises PinError before any request."""
    if not isinstance(pins, dict):
        raise PinError("pins: not an object")
    repo, revision = pins.get("repo"), pins.get("revision")
    if not isinstance(repo, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise PinError("repo must look like owner/name")
    if not isinstance(revision, str) or not HEX40.fullmatch(revision):
        raise PinError("revision must be 40 lowercase hex characters")
    files, vad = pins.get("files"), pins.get("vad")
    if not isinstance(files, list) or not files:
        raise PinError("files must be a non-empty list")
    if not isinstance(vad, dict):
        raise PinError("vad must be an object")
    plan: list[tuple[str, dict[str, Any]]] = []
    for entry in files:
        _check_entry(entry, "files")
        url = f"https://huggingface.co/{repo}/resolve/{revision}/{urllib.parse.quote(entry['name'])}"
        plan.append((url, entry))
    _check_entry(vad, "vad")
    vad_url = vad.get("url")
    if not isinstance(vad_url, str) or urllib.parse.urlsplit(vad_url).scheme != "https":
        raise PinError(f"{vad['name']}: url must be https")
    plan.append((vad_url, vad))
    names = [entry["name"] for _, entry in plan]
    if len(set(names)) != len(names):
        raise PinError("duplicate file names in pins")
    return plan


def is_present(dest: Path, revision: str, plan: list[tuple[str, dict[str, Any]]]) -> bool:
    """True when DEST carries the marker for this commit and every pinned file with its pinned size."""
    try:
        if (dest / MARKER).read_text() != revision + "\n":
            return False
        return all((dest / e["name"]).stat().st_size == e["size"] for _, e in plan)
    except OSError:
        return False


def fetch_file(opener: Opener, url: str, entry: dict[str, Any], target: Path) -> None:
    """Stream one file to TARGET, refusing a wrong byte count before hashing, then check the sha256."""
    name, size = entry["name"], entry["size"]
    received = 0
    try:
        with opener(url) as response, target.open("wb") as out:
            while True:
                chunk = response.read(min(CHUNK, size + 1 - received))
                if not chunk:
                    break
                received += len(chunk)
                if received > size:
                    raise FetchError(f"{name}: longer than the pinned size (expected {size} bytes, more arrived)")
                out.write(chunk)
    except FetchError:
        raise
    except Exception as exc:  # noqa: BLE001 -- reported by type only; the message may echo a response
        code = getattr(exc, "code", None)
        detail = f"{type(exc).__name__} {code}" if isinstance(code, int) else type(exc).__name__
        raise FetchError(f"{name}: fetch failed ({detail})") from None
    if received != size:
        raise FetchError(f"{name}: size mismatch (expected {size} bytes, got {received})")
    got = sha256_file(target)
    if got != entry["sha256"]:
        raise FetchError(f"{name}: sha256 mismatch (expected {entry['sha256']}, got {got})")


def fetch_all(pins: dict[str, Any], dest: Path, opener: Opener) -> bool:
    """Fetch into a temporary folder beside DEST and swap it in. Returns False when DEST was already complete."""
    plan = validate_pins(pins)
    revision = pins["revision"]
    if is_present(dest, revision, plan):
        return False
    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{dest.name}.fetch-", dir=parent))
    try:
        tmp.chmod(0o755)
        for url, entry in plan:
            target = tmp / entry["name"]
            fetch_file(opener, url, entry, target)
            target.chmod(0o644)
        marker = tmp / MARKER
        marker.write_text(revision + "\n")
        marker.chmod(0o644)
        if dest.exists() or dest.is_symlink():
            shutil.rmtree(dest) if dest.is_dir() and not dest.is_symlink() else dest.unlink()
        os.replace(tmp, dest)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return True


def main(argv: list[str] | None = None, opener: Opener = default_opener) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--pins", required=True, type=Path)
    parser.add_argument("--dest", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        pins = json.loads(args.pins.read_text())
        validate_pins(pins)
    except (OSError, ValueError) as exc:
        print(f"fetch-model: cannot read pins: {type(exc).__name__}", file=sys.stderr)
        return 2
    except PinError as exc:
        print(f"fetch-model: bad pins: {exc}", file=sys.stderr)
        return 2
    try:
        fetched = fetch_all(pins, args.dest, opener)
    except FetchError as exc:
        print(f"fetch-model: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"fetch-model: {type(exc).__name__} while writing {args.dest}", file=sys.stderr)
        return 1
    print(f"fetch-model: fetched into {args.dest}" if fetched else f"fetch-model: model already present in {args.dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
