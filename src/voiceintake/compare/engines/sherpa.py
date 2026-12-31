# SPDX-License-Identifier: AGPL-3.0-or-later
"""fp32 Parakeet and Fluid Speech Pro through sherpa-onnx, with production's recognizer settings (design D5)."""

from collections.abc import Mapping, Sequence
from pathlib import Path

import numpy as np

from voiceintake.compare.cuts import slice_cuts
from voiceintake.compare.engines.base import Cut, CutResult
from voiceintake.compare.errors import MODEL_NOT_CACHED, CompareError
from voiceintake.stt.audio import TARGET_RATE
from voiceintake.stt.engine import ModelMissingError
from voiceintake.stt.model_files import ModelPaths
from voiceintake.stt.model_files import find_model_files as _find_model_files
from voiceintake.stt.parakeet import Recognizer, SherpaRecognizer, group_tokens


def find_model_files(model_dir: Path) -> ModelPaths:
    """Locate the transducer files in `model_dir`; raise `model_not_cached` naming what is missing."""
    try:
        return _find_model_files(model_dir)
    except ModelMissingError as exc:
        raise CompareError(MODEL_NOT_CACHED, str(exc)) from exc


class SherpaCutEngine:
    """Decoding keys read from `decoding`: none (the recognizer settings are production's)."""

    def __init__(self, key: str, model_dir: Path, threads: int, decoding: Mapping[str, object]) -> None:
        self.key = key
        self._recognizer: Recognizer | None = SherpaRecognizer(find_model_files(model_dir), threads)

    def transcribe_cuts(self, audio: np.ndarray, cuts: Sequence[Cut]) -> list[CutResult]:
        recognizer = self._recognizer
        if recognizer is None:
            raise RuntimeError("engine is closed")
        results: list[CutResult] = []
        for cut, samples in zip(cuts, slice_cuts(audio, cuts), strict=True):
            if samples.size == 0:
                results.append(CutResult(text=""))
                continue
            raw = recognizer.recognize(samples)
            words = group_tokens(raw.tokens, raw.timestamps, len(samples) / TARGET_RATE, offset=cut.start)
            results.append(CutResult(text=raw.text.strip(), words=words))
        return results

    def close(self) -> None:
        self._recognizer = None
