# SPDX-License-Identifier: AGPL-3.0-or-later
"""The UAT walkthrough fixture generator (task 10.6): deterministic, and the output loads as `FAKE_FIXTURES`."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from voiceintake.stt.fake import file_sha256, load_fixtures

_BUILD = Path(__file__).parent / "fixtures" / "walkthrough" / "build.py"


def _load_build() -> ModuleType:
    spec = importlib.util.spec_from_file_location("walkthrough_build", _BUILD)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def build() -> ModuleType:
    return _load_build()


def test_build_is_deterministic_and_loads_as_fake_fixtures(build: ModuleType, tmp_path: Path) -> None:
    first = build.build(tmp_path / "a")
    second = build.build(tmp_path / "b")
    assert first.read_bytes() == second.read_bytes()

    loaded = load_fixtures(str(first))
    notes = build.load_notes()
    extra = build.load_notes(build.RETRANSCRIBE_FILE)
    assert len(loaded.recordings) == len(notes) + len(extra) >= 10
    assert loaded.model_name == "fake" and loaded.model_version == "0", "identity 1 is the default"
    for tree, group in (("device", notes), ("device-retranscribe", extra)):
        for note in group:
            audio = tmp_path / "a" / tree / "REC_FILE" / note["file"]
            recording = loaded.recordings[file_sha256(audio)]
            assert recording.duration_s == note["duration_s"]
            assert [s.text for s in recording.segments] == note["text"]
            assert recording.segments[-1].end == pytest.approx(note["duration_s"], abs=0.01)
            assert audio.read_bytes() == (tmp_path / "b" / tree / "REC_FILE" / note["file"]).read_bytes()


def test_retranscribe_notes_are_held_back_from_the_first_seed(build: ModuleType, tmp_path: Path) -> None:
    """The specs before 09 count the notes of notes.json: the three re-transcription notes are seeded by 09 itself."""
    build.build(tmp_path)
    seeded = {p.name for p in (tmp_path / "device" / "REC_FILE").rglob("*.wav")}
    later = {p.name for p in (tmp_path / "device-retranscribe" / "REC_FILE").rglob("*.wav")}
    extra = build.load_notes(build.RETRANSCRIBE_FILE)
    assert len(extra) == 3 and later == {Path(n["file"]).name for n in extra}
    assert not seeded & later
    # Each one is high-confidence (the High queue), with a category the seed has, and has a distinctive transcript.
    for n in extra:
        assert n["classification"]["confidence"] >= 0.8 and not n["classification"].get("proposal")
        assert n["classification"]["best"] in {"Journal", "Article", "VoiceIntake"}
    texts = [" ".join(n["text"]) for n in build.load_notes() + extra]
    assert len(set(texts)) == len(texts)


def test_notes_cover_the_walkthrough_shape(build: ModuleType) -> None:
    notes = build.load_notes()
    folders = {Path(n["file"]).parent.name for n in notes}
    assert len(folders) >= 3
    best = {n["classification"]["best"] for n in notes}
    assert {"Journal", "Article", "VoiceIntake"} <= best
    assert any(n["classification"].get("proposal") for n in notes)
    assert any(n["classification"]["confidence"] >= 0.8 for n in notes)
    assert any(n["classification"]["confidence"] < 0.8 and not n["classification"].get("proposal") for n in notes)
    for n in notes:
        # recorded_at is parsed from a YYMMDD_HHMM file name
        assert len(Path(n["file"]).stem) == 11


def test_a_duplicate_audio_is_refused(build: ModuleType, tmp_path: Path) -> None:
    note = {
        "file": "A/261101_0900.wav",
        "duration_s": 1.0,
        "tone_period": 20,
        "text": ["x"],
    }
    twin = {**note, "file": "A/261101_0901.wav"}
    with pytest.raises(ValueError, match="same audio"):
        build.build(tmp_path, [note, twin])


def test_main_needs_one_argument(build: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert build.main(["build.py"]) == 2
    assert build.main(["build.py", str(tmp_path)]) == 0
    assert "walkthrough fixtures" in capsys.readouterr().out
