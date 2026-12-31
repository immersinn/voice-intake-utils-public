# SPDX-License-Identifier: AGPL-3.0-or-later
"""The transcript-file helpers shared by the tag worker and the API (neither imports the other)."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from voiceintake import transcript_files
from voiceintake.transcript_files import (
    TranscriptFileError,
    TranscriptFileInvalid,
    TranscriptFileMissing,
    TranscriptFileUnreadable,
    inside,
    read_transcript_text,
)


def _sidecar(directory: Path, content: str, name: str = "t.json") -> str:
    directory.mkdir(exist_ok=True)
    path = directory / name
    path.write_text(content, encoding="utf-8")
    return str(path)


def test_inside_accepts_a_regular_file_in_the_folder_given_as_a_str_or_a_path(tmp_path: Path) -> None:
    root = tmp_path / "transcriptions"
    file = Path(_sidecar(root, "{}"))
    assert inside(root, str(file)) == file.resolve()
    assert inside(str(root), str(file)) == file.resolve()


@pytest.mark.parametrize("raw", [None, "", "no/such.json"], ids=["none", "empty", "missing"])
def test_inside_refuses_nothing_or_a_missing_file(tmp_path: Path, raw: str | None) -> None:
    assert inside(tmp_path, raw) is None


def test_inside_refuses_a_directory_a_file_outside_and_a_traversal(tmp_path: Path) -> None:
    root = tmp_path / "transcriptions"
    root.mkdir()
    outside = Path(_sidecar(tmp_path / "elsewhere", "{}"))
    assert inside(root, str(root)) is None
    assert inside(root, str(outside)) is None
    assert inside(root, str(root / ".." / "elsewhere" / "t.json")) is None
    (root / "link.json").symlink_to(outside)
    assert inside(root, str(root / "link.json")) is None  # a link out of the folder is resolved first


def test_read_transcript_text_joins_the_segments(tmp_path: Path) -> None:
    segments = [{"text": "first  line"}, {"text": "second"}, {"start": 1.0}]
    path = _sidecar(tmp_path, json.dumps({"segments": segments}))
    assert read_transcript_text(tmp_path, path) == "first line second"


@pytest.mark.parametrize("raw", [None, "", "no/such.json"])
def test_read_transcript_text_missing(tmp_path: Path, raw: str | None) -> None:
    with pytest.raises(TranscriptFileMissing, match="missing or outside the transcripts folder"):
        read_transcript_text(tmp_path, raw)


def test_read_transcript_text_outside_the_folder_is_never_read(tmp_path: Path) -> None:
    outside = _sidecar(tmp_path / "elsewhere", json.dumps({"segments": [{"text": "secret"}]}))
    with pytest.raises(TranscriptFileMissing) as raised:
        read_transcript_text(tmp_path / "transcriptions", outside)
    assert "secret" not in str(raised.value)


@pytest.mark.parametrize("content", ["not json {", "[1, 2]", '{"segments": [1]}'], ids=["syntax", "list", "segment"])
def test_read_transcript_text_invalid(tmp_path: Path, content: str) -> None:
    path = _sidecar(tmp_path, content)
    with pytest.raises(TranscriptFileInvalid, match="not a valid transcript") as raised:
        read_transcript_text(tmp_path, path)
    assert raised.value.__cause__ is None  # nothing of the file content is chained into logs


def test_read_transcript_text_unreadable_names_the_os_error_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Unreadable(Path):
        def read_text(self, *args: Any, **kwargs: Any) -> str:
            raise PermissionError("denied: /private/path")

    monkeypatch.setattr(transcript_files, "inside", lambda root, raw: Unreadable("t.json"))
    with pytest.raises(TranscriptFileUnreadable) as raised:
        read_transcript_text(tmp_path, "t.json")
    assert str(raised.value) == "the transcript JSON file is unreadable: PermissionError"
    assert isinstance(raised.value.__cause__, PermissionError)
    assert isinstance(raised.value, TranscriptFileError)


def test_the_worker_imports_no_api_module() -> None:
    """The worker and the API share `voiceintake.transcript_files`; neither package depends on the other."""
    code = "import sys, voiceintake.worker.tag; print([m for m in sys.modules if m.startswith('voiceintake.api')])"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)  # noqa: S603 -- fixed arguments
    assert out.stdout.strip() == "[]"


def _md(device_path: str) -> str:
    return (
        '---\nrecording_id: "r1"\noriginal_name: "a \\"b\\".mp3"\n'
        f"device_path: {device_path}\n"
        'language: "en"\n---\n\n# a "b".mp3\n\n[00:00] device_path: not front matter\n'
    )


def test_set_front_matter_device_path_changes_only_that_line(tmp_path: Path) -> None:
    path = tmp_path / "r1.md"
    path.write_bytes(_md("null").encode())
    path.chmod(0o640)
    assert transcript_files.set_front_matter_device_path(path, "REC_FILE/ä x/a.mp3") is True
    assert path.read_bytes().decode() == _md('"REC_FILE/ä x/a.mp3"')
    assert path.stat().st_mode & 0o777 == 0o640
    assert [p.name for p in tmp_path.iterdir()] == ["r1.md"]  # no temp file left
    assert transcript_files.set_front_matter_device_path(path, "REC_FILE/ä x/a.mp3") is False
    assert transcript_files.set_front_matter_device_path(path, None) is True
    assert path.read_bytes().decode() == _md("null")


@pytest.mark.parametrize("content", ["no front matter\n", "---\nlanguage: null\n---\nbody\n", "---\nx: 1\n", ""])
def test_set_front_matter_device_path_rejects_a_file_without_the_line(tmp_path: Path, content: str) -> None:
    path = tmp_path / "r1.md"
    path.write_text(content)
    with pytest.raises(ValueError):
        transcript_files.set_front_matter_device_path(path, "x")
    assert path.read_text() == content


def test_set_front_matter_device_path_missing_file_and_failed_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(FileNotFoundError):
        transcript_files.set_front_matter_device_path(tmp_path / "none.md", "x")
    path = tmp_path / "r1.md"
    path.write_text(_md("null"))

    def boom(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(transcript_files.os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        transcript_files.set_front_matter_device_path(path, "x")
    assert path.read_text() == _md("null")
    assert [p.name for p in tmp_path.iterdir()] == ["r1.md"]
