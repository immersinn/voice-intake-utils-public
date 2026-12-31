# SPDX-License-Identifier: AGPL-3.0-or-later
"""Baseline segment layout (compare-transcription-models D3): one JSON segment per non-empty VAD chunk."""

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from voiceintake.stt.engine import ModelInfo, TranscriptMeta
from voiceintake.stt.model_files import ModelPaths
from voiceintake.stt.parakeet import AudioChunk, ParakeetEngine, RawResult
from voiceintake.stt.writers import write_transcript

from .test_audio import write_wav

SR = 16000
CHUNK_MAX_S = 4.0
VAD_CHUNKS = [(1.0, 2.0), (5.0, 9.0), (16.0, 2.5), (19.0, 0.5)]  # (start_s, length_s); the 9 s chunk is over the limit
# After the hard limit the 9 s chunk is 4 s + 4 s + 1 s pieces at 5, 9 and 13 s: six chunks reach the recognizer.
SPANS = [(1.0, 3.0), (5.0, 9.0), (9.0, 13.0), (13.0, 14.0), (16.0, 18.5), (19.0, 19.5)]
# What the recognizer returns for each, in call order (placeholder text); "" and "  " are chunks with no speech.
TEXTS = ["alpha beta", "gamma", "", "gamma", "  ", "delta"]


class ScriptedVad:
    def split(self, samples: np.ndarray) -> list[AudioChunk]:
        return [AudioChunk(int(s * SR), samples[int(s * SR) : int((s + n) * SR)]) for s, n in VAD_CHUNKS]


class ScriptedRecognizer:
    def __init__(self) -> None:
        self.lengths: list[int] = []

    def recognize(self, samples: np.ndarray) -> RawResult:
        text = TEXTS[len(self.lengths)]
        self.lengths.append(len(samples))
        words = text.split()
        return RawResult(text, tuple("▁" + w for w in words), tuple(0.1 + 0.2 * i for i in range(len(words))), "en")


def test_baseline_writes_one_segment_per_nonempty_chunk(tmp_path: Path) -> None:
    wav = tmp_path / "a.wav"
    write_wav(wav, 20.0, SR)
    p = tmp_path / "x"
    recognizer = ScriptedRecognizer()
    engine = ParakeetEngine(
        ModelPaths(p, p, p, p, p),
        threads=1,
        chunk_max_s=CHUNK_MAX_S,
        info=ModelInfo("parakeet", "m", "v1"),
        vad=ScriptedVad(),
        recognizer=recognizer,
    )
    result = engine.transcribe(wav)
    meta = TranscriptMeta(
        uuid.uuid4(), "a.wav", None, None, result.duration_s, "parakeet", "m", "v", "en", datetime.now(UTC)
    )
    _, json_path = write_transcript(tmp_path / "out", meta, result)
    segments = json.loads(json_path.read_text(encoding="utf-8"))["segments"]

    # every post-limit chunk is recognised, empty ones included
    assert recognizer.lengths == [round((end - start) * SR) for start, end in SPANS]
    kept = [span for span, text in zip(SPANS, TEXTS, strict=True) if text.strip()]
    assert len(segments) == len(kept) == 4
    assert len(SPANS) - len(segments) == 2  # the two empty chunks are dropped, with no placeholder segment
    for seg, (start, end) in zip(segments, kept, strict=True):
        # the segment is the chunk span, not the word span; the tolerance covers float rounding of start + duration
        assert seg["start"] == pytest.approx(start, abs=1e-9)
        assert seg["end"] == pytest.approx(end, abs=1e-9)
        assert seg["end"] - seg["start"] <= CHUNK_MAX_S + 1e-9
        assert all(seg["start"] <= w["start"] <= w["end"] <= seg["end"] + 1e-9 for w in seg["words"])
    assert all(a["end"] <= b["start"] for a, b in zip(segments, segments[1:], strict=False))
