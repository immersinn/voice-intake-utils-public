# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pinned Silero VAD file the comparison cache fetches, with sha256 checking (production bakes its own copy)."""

import hashlib
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from voiceintake.stt.engine import ModelDownloadError

Downloader = Callable[[str, Path], None]


@dataclass(frozen=True)
class Pins:
    vad_url: str = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
    vad_sha256: str = "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6"
    vad_name: str = "silero_vad.onnx"


PINS = Pins()


def http_download(url: str, dest: Path) -> None:
    timeout = httpx.Timeout(30.0, read=120.0)
    with (
        httpx.stream("GET", url, follow_redirects=True, timeout=timeout) as response,
        dest.open("wb") as out,
    ):
        response.raise_for_status()
        for block in response.iter_bytes(1 << 20):
            out.write(block)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def _fetch(download: Downloader, url: str, dest: Path, expected: str) -> None:
    try:
        download(url, dest)
    except Exception as exc:
        raise ModelDownloadError(f"download of {url} failed: {exc}") from exc
    actual = _sha256(dest)
    if actual != expected:
        raise ModelDownloadError(f"checksum mismatch for {url}: expected {expected}, got {actual}")


def ensure_vad(cache_dir: Path, *, download: Downloader | None = None, pins: Pins = PINS) -> Path:
    """Fetch only the pinned Silero VAD file into `cache_dir` (the comparison cache).

    A file already there with the pinned sha256 is kept; otherwise it is downloaded through the sha256-checked
    `_fetch` and moved into place, so a refused download leaves nothing behind.
    """
    cache_dir = Path(cache_dir)
    dest = cache_dir / pins.vad_name
    if dest.is_file() and _sha256(dest) == pins.vad_sha256:
        return dest
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".download-", dir=cache_dir))
    except OSError as exc:
        raise ModelDownloadError(f"cannot prepare model cache {cache_dir}: {exc}") from exc
    try:
        tmp = work / "vad.onnx"
        _fetch(download or http_download, pins.vad_url, tmp, pins.vad_sha256)
        tmp.replace(dest)
    except OSError as exc:
        raise ModelDownloadError(f"cannot install the VAD file: {exc}") from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return dest
