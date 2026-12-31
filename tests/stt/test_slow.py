# SPDX-License-Identifier: AGPL-3.0-or-later
import hashlib
import time
from pathlib import Path

import httpx
import pytest

from voiceintake.compare.vad_pin import http_download
from voiceintake.config import Settings
from voiceintake.stt import create_engine
from voiceintake.stt.model_files import pinned_info

WAV_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/test_silero_vad.wav"
WAV_SHA = "89f17d9c94c4b31eb320f424628bcbc920abaddbee6e2760fd868bfb1d9a2e47"


@pytest.mark.slow
def test_real_fluid_model_gives_one_word_entry_per_word(tmp_path: Path, fluid_model_dir: Path) -> None:
    wav = tmp_path / "speech.wav"
    try:
        http_download(WAV_URL, wav)
    except httpx.HTTPError as exc:
        pytest.skip(f"cannot fetch test audio: {exc}")
    assert hashlib.sha256(wav.read_bytes()).hexdigest() == WAV_SHA

    engine = create_engine(Settings(_env_file=None, STT_THREADS=4), model_dir=fluid_model_dir)  # pyright: ignore[reportCallIssue]
    assert engine.info == pinned_info()
    assert engine.info.model_name == "FluidVoice-Labs/fluid-speech-pro-onnx"
    assert engine.info.model_version == "rev:fa588e9f87f1b9ad"
    started = time.monotonic()
    result = engine.transcribe(wav)
    elapsed = time.monotonic() - started
    print(f"language={result.language!r} duration={result.duration_s:.1f}s elapsed={elapsed:.1f}s")
    assert result.segments
    for segment in result.segments:
        assert segment.text.strip()
        assert " ".join(w.text for w in segment.words) == " ".join(segment.text.split())
        starts = [w.start for w in segment.words]
        assert starts == sorted(starts)
        assert all(w.end >= w.start for w in segment.words)
    assert elapsed / result.duration_s < 1.0
    assert result.segments[-1].end <= result.duration_s + 0.5
