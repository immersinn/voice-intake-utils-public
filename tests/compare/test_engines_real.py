# SPDX-License-Identifier: AGPL-3.0-or-later
"""Opt-in: each adapter on the first cuts of the committed fixture, with real models.

Set VI_COMPARE_MODELS_DIR to a directory holding one folder per model key (`<dir>/<key>/`) and run `uv run pytest -m
slow tests/compare/test_engines_real.py`. Skipped otherwise, and never part of `make check`. Asserts counts, lengths
and types only: the fixture is a personal recording.
"""

import os
from pathlib import Path

import pytest
from public_snapshot import IN_PUBLIC_SNAPSHOT

from voiceintake.compare.cuts import check_cut_lengths
from voiceintake.compare.engines import factory
from voiceintake.compare.engines.base import Cut
from voiceintake.stt.audio import decode_audio

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "audio" / "01a1e1b3-4b55-7734-9ca2-35e626daf0ad.mp3"
CUTS = [Cut(0, 0.5, 6.5), Cut(1, 7.0, 15.0), Cut(2, 16.0, 24.0)]  # fixed bounds within the fixture's 86 s
MODELS = [
    ("parakeet-tdt-0.6b-v3-fp32", factory.LIB_SHERPA),
    ("fluid-speech-pro", factory.LIB_SHERPA),
    ("whisper-large-v3", factory.LIB_WHISPER),
    ("qwen3-asr-1.7b", factory.LIB_QWEN),
    ("granite-speech-5.0-2b", factory.LIB_GRANITE),
]


@pytest.mark.slow
@pytest.mark.parametrize(("key", "library"), MODELS)
def test_real_model_on_fixture_cuts(key: str, library: str) -> None:
    root = os.environ.get("VI_COMPARE_MODELS_DIR")
    if not root:
        pytest.skip("VI_COMPARE_MODELS_DIR is not set")
    model_dir = Path(root) / key
    if not model_dir.is_dir():
        pytest.skip(f"no model folder {model_dir}")
    if IN_PUBLIC_SNAPSHOT:
        pytest.skip("the recording is not in the public snapshot")
    audio = decode_audio(FIXTURE)
    check_cut_lengths(CUTS, factory.max_cut_seconds(library))
    engine = factory.load_engine(library, key, model_dir, 4, {})
    try:
        results = engine.transcribe_cuts(audio, CUTS)
    finally:
        engine.close()
    assert len(results) == len(CUTS)
    assert sum(1 for r in results if r.text.strip()) >= 1
    for cut, result in zip(CUTS, results, strict=True):
        assert isinstance(result.text, str)
        if result.words:
            starts = [w.start for w in result.words]
            assert starts == sorted(starts)
            assert cut.start - 0.1 <= starts[0]
            assert result.words[-1].end <= cut.end + 0.5
