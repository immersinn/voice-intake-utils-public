# SPDX-License-Identifier: AGPL-3.0-or-later
import hashlib
import json
import wave
from pathlib import Path

import pytest

from voiceintake.config import Settings
from voiceintake.stt import create_engine
from voiceintake.stt.engine import DecodeError
from voiceintake.stt.fake import DEFAULT_TEXT, FALLBACK_DURATION_S, FixtureEngine, load_fixtures


def settings(**over: object) -> Settings:
    values: dict[str, object] = {"STT_ENGINE": "fake", "VI_ALLOW_FAKES": True, **over}
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue]


def write_fixtures(tmp_path: Path, audio: Path) -> Path:
    digest = hashlib.sha256(audio.read_bytes()).hexdigest()
    path = tmp_path / "fixtures.json"
    path.write_text(
        json.dumps(
            {
                "recordings": {
                    digest: {
                        "duration_s": 42.0,
                        "language": "en",
                        "segments": [
                            {"start": 0.0, "end": 6.0, "text": "one two  three"},
                            {"start": 6, "end": 7, "text": ""},
                        ],
                    }
                }
            }
        )
    )
    return path


def make_wav(path: Path, seconds: float = 0.5) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x01\x00" * int(16000 * seconds))
    return path


def test_hash_match_returns_the_fixture(tmp_path: Path) -> None:
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"not really audio")
    engine = create_engine(settings(FAKE_FIXTURES=str(write_fixtures(tmp_path, audio))))
    assert isinstance(engine, FixtureEngine)
    assert (engine.info.engine, engine.info.model_name) == ("fake", "fake")
    result = engine.transcribe(audio)
    assert (result.duration_s, result.language) == (42.0, "en")
    first, second = result.segments
    assert first.text == "one two  three"
    assert [(w.text, w.start, w.end) for w in first.words] == [
        ("one", 0.0, 2.0),
        ("two", 2.0, 4.0),
        ("three", 4.0, 6.0),
    ]
    assert second.words == ()


def test_miss_decodes_the_real_duration(tmp_path: Path) -> None:
    audio = make_wav(tmp_path / "x.wav", 0.5)
    other = tmp_path / "other.bin"
    other.write_bytes(b"other")
    engine = create_engine(settings(FAKE_FIXTURES=str(write_fixtures(tmp_path, other))))
    result = engine.transcribe(audio)
    assert result.segments[0].text == DEFAULT_TEXT
    assert result.duration_s == pytest.approx(0.5, abs=0.05)
    assert result.language is None


def test_undecodable_miss_without_fixtures_uses_the_fixed_duration(tmp_path: Path) -> None:
    audio = tmp_path / "junk.mp3"
    audio.write_bytes(b"junk")
    result = create_engine(settings()).transcribe(audio)
    assert result.duration_s == FALLBACK_DURATION_S
    assert result.segments[0].text == DEFAULT_TEXT


def test_missing_audio_is_a_decode_error(tmp_path: Path) -> None:
    with pytest.raises(DecodeError, match="cannot read"):
        create_engine(settings()).transcribe(tmp_path / "gone.wav")


def test_bad_fixture_files_are_value_errors(tmp_path: Path) -> None:
    assert load_fixtures(None).recordings == {}
    with pytest.raises(ValueError, match="cannot be read"):
        load_fixtures(str(tmp_path / "missing.json"))
    bad = tmp_path / "bad.json"
    for text in ("{", '{"recordings": {"x": {"duration_s": 1, "segments": []}}}', '{"extra": 1}'):
        bad.write_text(text)
        with pytest.raises(ValueError, match="is not valid"):
            load_fixtures(str(bad))
    bad.write_text('{"recordings": {"x": {"duration_s": 1, "segments": [{"start": 2, "end": 1, "text": "a"}]}}}')
    with pytest.raises(ValueError, match="end is before its start"):
        load_fixtures(str(bad))


def test_an_invalid_fixture_error_does_not_repeat_the_transcript_text(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    segment = {"start": 0, "end": 1, "text": 42, "secret": "a note"}
    bad.write_text(json.dumps({"recordings": {"x": {"duration_s": 1, "segments": [segment]}}}))
    with pytest.raises(ValueError, match="is not valid") as caught:
        load_fixtures(str(bad))
    assert "a note" not in str(caught.value)
    assert "secret" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


@pytest.mark.parametrize(
    "proposal",
    [
        {"name": "Ok", "kind": "diary", "description": "d"},
        {"name": "x" * 61, "kind": "journal", "description": "d"},
    ],
)
def test_a_bad_proposal_is_rejected_without_the_text(tmp_path: Path, proposal: dict[str, str]) -> None:
    classification = {"best": "Journal", "confidence": 0.5, "proposal": proposal}
    recording = {
        "duration_s": 1,
        "segments": [{"start": 0, "end": 1, "text": "a note"}],
        "classification": classification,
    }
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"recordings": {"x": recording}}))
    with pytest.raises(ValueError, match="is not valid") as caught:
        load_fixtures(str(bad))
    assert "diary" not in str(caught.value)
    assert "xxxx" not in str(caught.value)
