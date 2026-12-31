# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from voiceintake.stt.engine import Segment, TranscriptionResult, TranscriptMeta, Word
from voiceintake.stt.writers import format_timestamp, parse_front_matter, write_transcript


def meta(**over: object) -> TranscriptMeta:
    values: dict[str, object] = {
        "recording_id": uuid.uuid4(),
        "original_name": 'My "note": #1.mp3',
        "device_path": "RECORD/FOLDER_A/note.mp3",
        "recorded_at": datetime(2026, 11, 1, 10, 30, tzinfo=UTC),
        "duration_s": 75.5,
        "engine": "parakeet",
        "model": "nvidia/parakeet-tdt-0.6b-v3",
        "model_version": "sha256:abcd",
        "language": "en",
        "created_at": datetime(2026, 11, 16, 12, 0, 1, tzinfo=UTC),
    }
    values.update(over)
    return TranscriptMeta(**values)  # type: ignore[arg-type]


RESULT = TranscriptionResult(
    (
        Segment(0.0, 4.0, "hello: world", (Word(0.0, 2.0, "hello:"), Word(2.0, 4.0, "world"))),
        Segment(3725.0, 3730.0, "late", ()),
    ),
    3730.0,
    "en",
)


def test_front_matter_round_trips(tmp_path: Path) -> None:
    m = meta()
    md, _ = write_transcript(tmp_path, m, RESULT)
    fm = parse_front_matter(md.read_text())
    assert list(fm) == [
        "recording_id", "original_name", "device_path", "recorded_at", "duration_s",
        "engine", "model", "model_version", "language", "created_at",
    ]  # fmt: skip
    assert fm["recording_id"] == str(m.recording_id)
    assert fm["original_name"] == m.original_name
    assert fm["device_path"] == m.device_path
    assert datetime.fromisoformat(fm["recorded_at"]) == m.recorded_at
    assert datetime.fromisoformat(fm["created_at"]) == m.created_at
    assert fm["duration_s"] == 75.5
    assert (fm["engine"], fm["model"], fm["model_version"], fm["language"]) == (
        "parakeet",
        m.model,
        "sha256:abcd",
        "en",
    )


def test_null_values(tmp_path: Path) -> None:
    md, _ = write_transcript(tmp_path, meta(recorded_at=None, language=None), RESULT)
    fm = parse_front_matter(md.read_text())
    assert fm["recorded_at"] is None
    assert fm["language"] is None


def test_body_lines(tmp_path: Path) -> None:
    md, _ = write_transcript(tmp_path, meta(), RESULT)
    lines = md.read_text().splitlines()
    assert "[00:00] hello: world" in lines
    assert "[1:02:05] late" in lines


def test_segment_line_breaks_collapsed(tmp_path: Path) -> None:
    result = TranscriptionResult((Segment(1.0, 2.0, "one\n---\ntwo", ()),), 2.0, None)
    md, _ = write_transcript(tmp_path, meta(), result)
    assert md.read_text().splitlines()[-1] == "[00:01] one --- two"


def test_format_timestamp() -> None:
    assert format_timestamp(0) == "[00:00]"
    assert format_timestamp(75.9) == "[01:15]"
    assert format_timestamp(3600) == "[1:00:00]"
    assert format_timestamp(-1) == "[00:00]"


def test_json_sidecar_and_paths(tmp_path: Path) -> None:
    m = meta()
    md, js = write_transcript(tmp_path / "out", m, RESULT)
    assert md == tmp_path / "out" / f"{m.recording_id}.md"
    assert js == tmp_path / "out" / f"{m.recording_id}.json"
    data = json.loads(js.read_text())
    assert set(data) == {"recording_id", "engine", "model", "model_version", "language", "duration_s", "segments"}
    assert data["segments"][0] == {
        "start": 0.0,
        "end": 4.0,
        "text": "hello: world",
        "words": [{"start": 0.0, "end": 2.0, "text": "hello:"}, {"start": 2.0, "end": 4.0, "text": "world"}],
    }
    assert data["segments"][1]["words"] == []
    assert data["duration_s"] == 3730.0


def test_atomic_write_leaves_no_temp_files(tmp_path: Path) -> None:
    write_transcript(tmp_path, meta(), RESULT)
    assert sorted(p.suffix for p in tmp_path.iterdir()) == [".json", ".md"]


def test_failed_write_cleans_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(src: object, dst: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr("voiceintake.stt.writers.os.replace", boom)
    with pytest.raises(OSError):
        write_transcript(tmp_path, meta(), RESULT)
    assert list(tmp_path.iterdir()) == []


def _fail_markdown_publish(monkeypatch: pytest.MonkeyPatch) -> None:
    real_replace = os.replace

    def second_fails(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        if str(dst).endswith(".md"):
            raise OSError("disk")
        real_replace(src, dst)

    monkeypatch.setattr("voiceintake.stt.writers.os.replace", second_fails)


def test_failed_markdown_publish_removes_the_json_sidecar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fail_markdown_publish(monkeypatch)
    with pytest.raises(OSError):
        write_transcript(tmp_path, meta(), RESULT)
    assert list(tmp_path.iterdir()) == []  # the JSON published first is gone, and no temp file is left


def test_failed_markdown_publish_restores_replaced_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    m = meta()
    old_json, old_md = tmp_path / f"{m.recording_id}.json", tmp_path / f"{m.recording_id}.md"
    old_json.write_text("{}\n")
    old_md.write_text("earlier\n")
    _fail_markdown_publish(monkeypatch)
    with pytest.raises(OSError):
        write_transcript(tmp_path, m, RESULT)
    assert sorted(tmp_path.iterdir()) == sorted([old_json, old_md])
    assert (old_json.read_text(), old_md.read_text()) == ("{}\n", "earlier\n")


def test_failed_staging_leaves_nothing(tmp_path: Path) -> None:
    # a lone surrogate cannot be encoded as UTF-8, so staging the Markdown fails after the JSON was staged
    with pytest.raises(UnicodeEncodeError):
        write_transcript(tmp_path, meta(original_name="bad \ud800.mp3"), RESULT)
    assert list(tmp_path.iterdir()) == []


def test_overwrite_leaves_no_backups(tmp_path: Path) -> None:
    m = meta()
    for suffix in (".json", ".md"):
        (tmp_path / f"{m.recording_id}{suffix}").write_text("earlier\n")
    write_transcript(tmp_path, m, RESULT)
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"{m.recording_id}.json", f"{m.recording_id}.md"]
    assert (tmp_path / f"{m.recording_id}.md").read_text().startswith("---\n")


def test_parse_front_matter_errors() -> None:
    with pytest.raises(ValueError):
        parse_front_matter("no front matter")
    with pytest.raises(ValueError):
        parse_front_matter('---\na: "b"\n')
