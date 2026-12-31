# SPDX-License-Identifier: AGPL-3.0-or-later
from pathlib import Path

import numpy as np
import pytest

from voiceintake.stt.engine import DecodeError, ModelInfo, Word
from voiceintake.stt.fake import FakeEngine
from voiceintake.stt.model_files import ModelPaths
from voiceintake.stt.parakeet import (
    AudioChunk,
    ParakeetEngine,
    RawResult,
    build_segment,
    group_tokens,
    limit_chunks,
    pick_language,
    stitch,
)

from .test_audio import write_wav

SR = 16000


def test_group_tokens_into_words() -> None:
    tokens = ["▁he", "llo", "▁wor", "ld", "."]
    words = group_tokens(tokens, [0.1, 0.3, 0.6, 0.8, 0.9], chunk_end=1.2)
    assert words == (Word(0.1, 0.6, "hello"), Word(0.6, 1.2, "world."))


def test_group_tokens_offset_and_leading_piece_without_marker() -> None:
    words = group_tokens(["a", "▁", "b"], [0.0, 0.5, 0.6], chunk_end=1.0, offset=10.0)
    assert words == (Word(10.0, 10.5, "a"), Word(10.5, 11.0, "b"))


def test_group_tokens_leading_spaces_start_words() -> None:
    words = group_tokens([" he", "llo", " world", "."], [0.1, 0.3, 0.6, 0.9], chunk_end=1.2)
    assert words == (Word(0.1, 0.6, "hello"), Word(0.6, 1.2, "world."))


def test_group_tokens_without_any_marker_is_one_word() -> None:
    assert group_tokens(["he", "llo", "!"], [0.1, 0.3, 0.6], chunk_end=1.0) == (Word(0.1, 1.0, "hello!"),)


def test_group_tokens_punctuation_attaches_to_the_previous_word() -> None:
    words = group_tokens(["▁Hi", ",", "▁you", "?"], [0.0, 0.2, 0.4, 0.7], chunk_end=1.0)
    assert [w.text for w in words] == ["Hi,", "you?"]


def test_group_tokens_empty_token_is_ignored() -> None:
    words = group_tokens(["▁a", "", "▁b", ""], [0.0, 0.1, 0.2, 0.3], chunk_end=1.0)
    assert [w.text for w in words] == ["a", "b"]
    assert group_tokens([""], [0.0], 1.0) == ()


def test_group_tokens_timestamps_never_go_back() -> None:
    words = group_tokens(["▁a", "▁b", "▁c"], [0.5, 0.2, 0.9], chunk_end=1.0)
    starts = [w.start for w in words]
    assert starts == sorted(starts)
    assert all(w.end >= w.start for w in words)
    assert [w.end for w in words] == sorted(w.end for w in words)


@pytest.mark.parametrize("marker", ["▁", " "])
def test_segment_text_equals_the_words_joined(marker: str) -> None:
    pieces = ["He", "llo", ",", marker + "wor", "ld", marker + "ok", "."]
    text = "Hello, world ok."
    segment = build_segment(RawResult(text, tuple(pieces), tuple(i * 0.1 for i in range(7))), 0.0, 1.0)
    assert segment is not None
    assert " ".join(w.text for w in segment.words) == segment.text


def test_group_tokens_empty() -> None:
    assert group_tokens([], [], 1.0) == ()


def test_stitch_three_chunks_offsets_to_recording_time() -> None:
    def chunk(start_s: float, dur_s: float) -> AudioChunk:
        return AudioChunk(int(start_s * SR), np.zeros(int(dur_s * SR), dtype=np.float32))

    def raw(text: str, ts: list[float]) -> RawResult:
        toks = ["▁" + w for w in text.split()]
        return RawResult(text, tuple(toks), tuple(ts), "en")

    segments = stitch(
        [
            (chunk(1.0, 2.0), raw("one two", [0.0, 1.0])),
            (chunk(10.0, 3.0), raw("three", [0.5])),
            (chunk(61.5, 1.0), raw("four five", [0.0, 0.5])),
        ]
    )
    assert [(s.start, s.end, s.text) for s in segments] == [
        (1.0, 3.0, "one two"),
        (10.0, 13.0, "three"),
        (61.5, 62.5, "four five"),
    ]
    assert segments[0].words == (Word(1.0, 2.0, "one"), Word(2.0, 3.0, "two"))
    assert segments[1].words == (Word(10.5, 13.0, "three"),)
    assert segments[2].words[1] == Word(62.0, 62.5, "five")


def test_limit_chunks_splits_long_segment_with_offsets() -> None:
    long = AudioChunk(10 * SR, np.zeros(75 * SR, dtype=np.float32))
    pieces = limit_chunks([long], 30)
    assert [len(p.samples) / SR for p in pieces] == [30, 30, 15]
    assert [p.start_sample / SR for p in pieces] == [10, 40, 70]


def test_limit_chunks_leaves_short_segments_unchanged() -> None:
    zeros = np.zeros
    chunks = [AudioChunk(0, zeros(5 * SR, dtype=np.float32)), AudioChunk(7 * SR, zeros(30 * SR, dtype=np.float32))]
    assert [(c.start_sample, len(c.samples)) for c in limit_chunks(chunks, 30)] == [
        (c.start_sample, len(c.samples)) for c in chunks
    ]


def test_engine_limits_chunks_before_recognition(tmp_path: Path) -> None:
    wav = tmp_path / "a.wav"
    write_wav(wav, 4.0, SR)
    engine = ParakeetEngine(
        paths(tmp_path),
        threads=1,
        chunk_max_s=1,
        info=ModelInfo("parakeet", "m", "v1"),
        vad=FakeVad(),
        recognizer=FakeRecognizer(),
    )
    result = engine.transcribe(wav)
    assert len(result.segments) == 4
    assert result.segments[3].start == pytest.approx(3.0, abs=0.05)


def test_blank_chunk_is_dropped() -> None:
    assert build_segment(RawResult("  ", (), (), None), 0.0, 1.0) is None


def test_pick_language() -> None:
    assert pick_language([]) is None
    assert pick_language([RawResult("a", (), (), None)]) is None
    results = [RawResult("a", (), (), "de"), RawResult("b", (), (), "en"), RawResult("c", (), (), "en")]
    assert pick_language(results) == "en"


class FakeVad:
    def split(self, samples: np.ndarray) -> list[AudioChunk]:
        half = len(samples) // 2
        return [AudioChunk(0, samples[:half]), AudioChunk(half, samples[half:])]


class FakeRecognizer:
    def __init__(self) -> None:
        self.n = 0

    def recognize(self, samples: np.ndarray) -> RawResult:
        self.n += 1
        return RawResult(f"chunk{self.n}", (f"▁chunk{self.n}",), (0.0,), "en")


def paths(tmp_path: Path) -> ModelPaths:
    p = tmp_path / "x"
    return ModelPaths(p, p, p, p, p)


def test_engine_pipeline_with_fake_seams(tmp_path: Path) -> None:
    wav = tmp_path / "a.wav"
    write_wav(wav, 4.0, SR)
    engine = ParakeetEngine(
        paths(tmp_path),
        threads=1,
        chunk_max_s=30,
        info=ModelInfo("parakeet", "m", "v1"),
        vad=FakeVad(),
        recognizer=FakeRecognizer(),
    )
    assert engine.info.engine == "parakeet"
    assert engine.info.model_version == "v1"
    assert engine.info.model_name == "m"
    result = engine.transcribe(wav)
    assert result.language == "en"
    assert result.duration_s == pytest.approx(4.0, abs=0.05)
    assert [s.text for s in result.segments] == ["chunk1", "chunk2"]
    assert result.segments[1].start == pytest.approx(2.0, abs=0.05)


def test_engine_propagates_decode_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"nope")
    engine = ParakeetEngine(
        paths(tmp_path),
        threads=1,
        chunk_max_s=30,
        info=ModelInfo("parakeet", "m", "v1"),
        vad=FakeVad(),
        recognizer=FakeRecognizer(),
    )
    with pytest.raises(DecodeError):
        engine.transcribe(bad)


def test_fake_engine(tmp_path: Path) -> None:
    engine = FakeEngine()
    result = engine.transcribe(tmp_path / "whatever.wav")
    assert result.segments[0].text == "hello world"
    assert engine.info.engine == "fake"
    with pytest.raises(DecodeError):
        FakeEngine(raise_decode_error=True).transcribe(tmp_path / "x")
    with pytest.raises(FileNotFoundError):
        FakeEngine(decode=True).transcribe(tmp_path / "missing.wav")
    wav = tmp_path / "a.wav"
    write_wav(wav, 2.0, SR)
    assert FakeEngine(decode=True).transcribe(wav).duration_s == pytest.approx(2.0, abs=0.05)
