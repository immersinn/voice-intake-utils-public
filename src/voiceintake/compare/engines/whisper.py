# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whisper large-v3 through faster-whisper on the CPU, float32 (design D5)."""

import importlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from voiceintake.compare.cuts import slice_cuts
from voiceintake.compare.engines.base import Cut, CutResult
from voiceintake.stt.engine import Word

# The D5 settings; the registry's `decoding` may override these keys, and no others are passed on.
DEFAULT_DECODING: dict[str, object] = {
    "language": "en",
    "beam_size": 5,
    "temperature": 0,
    "condition_on_previous_text": False,
    "vad_filter": False,
    "word_timestamps": True,
}


def _import(name: str) -> Any:
    return importlib.import_module(name)


class WhisperCutEngine:
    """Decoding keys read from `decoding`: language, beam_size, temperature, condition_on_previous_text, vad_filter,
    word_timestamps. `avg_logprob` of a cut is the mean of its segments' values, `no_speech_prob` their maximum."""

    def __init__(self, key: str, model_dir: Path, threads: int, decoding: Mapping[str, object]) -> None:
        self.key = key
        self._options = {name: decoding.get(name, default) for name, default in DEFAULT_DECODING.items()}
        faster_whisper: Any = _import("faster_whisper")
        self._model: Any = faster_whisper.WhisperModel(
            str(model_dir), device="cpu", compute_type="float32", cpu_threads=threads
        )

    def transcribe_cuts(self, audio: np.ndarray, cuts: Sequence[Cut]) -> list[CutResult]:
        results: list[CutResult] = []
        for cut, samples in zip(cuts, slice_cuts(audio, cuts), strict=True):
            if samples.size == 0:
                results.append(CutResult(text=""))
                continue
            segments, _info = self._model.transcribe(samples, **self._options)
            segments = list(segments)
            words = (
                tuple(
                    Word(w.start + cut.start, w.end + cut.start, w.word.strip())
                    for segment in segments
                    for w in (segment.words or [])
                    if w.word.strip()
                )
                if self._options["word_timestamps"]
                else None
            )
            results.append(
                CutResult(
                    text=" ".join(t for t in (s.text.strip() for s in segments) if t),
                    words=words,
                    avg_logprob=sum(s.avg_logprob for s in segments) / len(segments) if segments else None,
                    no_speech_prob=max(s.no_speech_prob for s in segments) if segments else None,
                )
            )
        return results

    def close(self) -> None:
        self._model = None
