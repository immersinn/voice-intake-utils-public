# SPDX-License-Identifier: AGPL-3.0-or-later
import hashlib
from pathlib import Path

import pytest

from voiceintake.compare.vad_pin import Downloader, Pins, ensure_vad, http_download
from voiceintake.stt.engine import ModelDownloadError

DATA = b"silero bytes"


def _writes(data: bytes) -> Downloader:
    def download(_url: str, dest: Path) -> None:
        dest.write_bytes(data)

    return download


PINS = Pins(vad_url="http://example.invalid/silero_vad.onnx", vad_sha256=hashlib.sha256(DATA).hexdigest())


def test_downloads_only_the_vad_file_and_checks_its_hash(tmp_path: Path) -> None:
    urls: list[str] = []

    def download(url: str, dest: Path) -> None:
        urls.append(url)
        dest.write_bytes(DATA)

    path = ensure_vad(tmp_path / "vad", download=download, pins=PINS)
    assert path == tmp_path / "vad" / "silero_vad.onnx"
    assert path.read_bytes() == DATA
    assert urls == [PINS.vad_url]
    assert [p.name for p in (tmp_path / "vad").iterdir()] == ["silero_vad.onnx"]


def test_a_file_with_the_right_hash_is_kept_without_download(tmp_path: Path) -> None:
    (tmp_path / "silero_vad.onnx").write_bytes(DATA)

    def download(url: str, dest: Path) -> None:
        raise AssertionError("must not download")

    assert ensure_vad(tmp_path, download=download, pins=PINS).read_bytes() == DATA


def test_a_hash_mismatch_is_refused_and_leaves_nothing(tmp_path: Path) -> None:
    with pytest.raises(ModelDownloadError, match="checksum mismatch"):
        ensure_vad(tmp_path, download=_writes(b"tampered"), pins=PINS)
    assert list(tmp_path.iterdir()) == []


def test_a_wrong_existing_file_is_replaced(tmp_path: Path) -> None:
    (tmp_path / "silero_vad.onnx").write_bytes(b"old")
    ensure_vad(tmp_path, download=_writes(DATA), pins=PINS)
    assert (tmp_path / "silero_vad.onnx").read_bytes() == DATA


def test_an_unwritable_cache_is_a_download_error(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(ModelDownloadError, match="cannot prepare"):
        ensure_vad(blocker / "sub", download=_writes(b""), pins=PINS)


def test_install_failure_is_a_download_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: Path, target: object) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", boom)
    with pytest.raises(ModelDownloadError, match="cannot install"):
        ensure_vad(tmp_path, download=_writes(DATA), pins=PINS)


def test_http_download_follows_redirect_and_writes_file(tmp_path: Path) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    import httpx

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", "/real")
                self.end_headers()
            elif self.path == "/real":
                self.send_response(200)
                self.send_header("Content-Length", "5")
                self.end_headers()
                self.wfile.write(b"hello")
            else:
                self.send_error(404)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        dest = tmp_path / "out"
        http_download(base + "/start", dest)
        assert dest.read_bytes() == b"hello"
        with pytest.raises(httpx.HTTPStatusError):
            http_download(base + "/missing", tmp_path / "out2")
    finally:
        server.shutdown()
        server.server_close()
