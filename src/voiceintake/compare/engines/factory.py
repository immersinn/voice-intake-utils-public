# SPDX-License-Identifier: AGPL-3.0-or-later
"""Load a candidate engine by the library id its registry entry names (design D5)."""

from collections.abc import Mapping
from pathlib import Path

from voiceintake.compare.engines.base import CutEngine
from voiceintake.compare.errors import ENGINE_ERROR, CompareError

LIB_SHERPA = "sherpa-onnx"
LIB_WHISPER = "faster-whisper"
LIB_QWEN = "transformers-qwen3-asr"
LIB_GRANITE = "transformers-granite-speech"

# The longest cut each library takes, in seconds: Whisper's window is 30 s; sherpa's offline transducer takes the
# production chunk limit (STT_CHUNK_MAX_S, default 30) with a wide margin; Granite's limit is about 2 minutes; Qwen3-ASR
# takes far longer clips than a VAD chunk, so 120 s is conservative.
MAX_CUT_S: dict[str, float] = {LIB_SHERPA: 60.0, LIB_WHISPER: 30.0, LIB_QWEN: 120.0, LIB_GRANITE: 120.0}


def max_cut_seconds(library: str) -> float:
    try:
        return MAX_CUT_S[library]
    except KeyError:
        raise CompareError(ENGINE_ERROR, f"unknown library {library!r}") from None


def load_engine(library: str, key: str, model_dir: Path, threads: int, decoding: Mapping[str, object]) -> CutEngine:
    """Load the adapter for `library`. The adapter module is imported here, so the heavy libraries load only now."""
    if library == LIB_SHERPA:
        from voiceintake.compare.engines.sherpa import SherpaCutEngine

        return SherpaCutEngine(key, model_dir, threads, decoding)
    if library == LIB_WHISPER:
        from voiceintake.compare.engines.whisper import WhisperCutEngine

        return WhisperCutEngine(key, model_dir, threads, decoding)
    if library == LIB_QWEN:
        from voiceintake.compare.engines.transformers_asr import QwenCutEngine

        return QwenCutEngine(key, model_dir, threads, decoding)
    if library == LIB_GRANITE:
        from voiceintake.compare.engines.transformers_asr import GraniteCutEngine

        return GraniteCutEngine(key, model_dir, threads, decoding)
    raise CompareError(ENGINE_ERROR, f"unknown library {library!r}")
