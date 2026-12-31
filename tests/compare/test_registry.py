# SPDX-License-Identifier: AGPL-3.0-or-later
import re
import subprocess
import sys
from importlib import metadata

import pytest

from voiceintake.compare import registry, sample
from voiceintake.compare.engines.factory import LIB_SHERPA, LIB_WHISPER, max_cut_seconds
from voiceintake.compare.errors import TOO_MANY_MODELS, UNKNOWN_MODEL, CompareError

DEFAULT_KEYS = [
    "parakeet-tdt-0.6b-v3-fp32",
    "whisper-large-v3",
    "qwen3-asr-1.7b",
    "granite-speech-5.0-2b",
    "fluid-speech-pro",
]


def test_default_set_is_the_five_candidates_in_order() -> None:
    assert [e.key for e in registry.select_models(None)] == DEFAULT_KEYS
    assert list(registry.DEFAULT_SET) == DEFAULT_KEYS


def test_every_revision_is_a_full_commit_and_keys_are_unique() -> None:
    assert all(re.fullmatch(r"[0-9a-f]{40}", e.revision) for e in registry.CANDIDATES)
    assert len({e.revision for e in registry.CANDIDATES}) == len(registry.CANDIDATES)
    assert len(registry.REGISTRY) == len(registry.CANDIDATES)


def test_parakeet_family_is_int8_fp32_and_fluid() -> None:
    families = {e.key: e.family for e in registry.CANDIDATES}
    assert families["parakeet-tdt-0.6b-v3-fp32"] == "parakeet"
    assert families["fluid-speech-pro"] == "parakeet"
    assert registry.baseline_entry().family == "parakeet"
    assert families["whisper-large-v3"] == "whisper"
    assert len({families[k] for k in ("qwen3-asr-1.7b", "granite-speech-5.0-2b", "whisper-large-v3")}) == 3


def test_baseline_entry_is_the_production_pin_and_not_a_candidate() -> None:
    baseline = registry.baseline_entry()
    assert baseline.key == "parakeet-tdt-0.6b-v3-int8"
    assert (baseline.model_name, baseline.model_version) == sample.baseline_identity()
    assert baseline.engine == "parakeet"
    assert baseline.key not in registry.REGISTRY


def test_decoding_and_cut_limits() -> None:
    whisper = registry.REGISTRY["whisper-large-v3"]
    assert dict(whisper.decoding) == {
        "language": "en",
        "beam_size": 5,
        "temperature": 0,
        "condition_on_previous_text": False,
        "vad_filter": False,
        "word_timestamps": True,
    }
    assert dict(registry.REGISTRY["qwen3-asr-1.7b"].decoding) == {"language": "English"}
    assert dict(registry.REGISTRY["granite-speech-5.0-2b"].decoding) == {"num_beams": 1}
    assert dict(registry.REGISTRY["fluid-speech-pro"].decoding) == {}
    assert whisper.max_cut_s == max_cut_seconds(LIB_WHISPER)
    assert registry.REGISTRY["fluid-speech-pro"].library == LIB_SHERPA
    with pytest.raises(TypeError):
        whisper.decoding["beam_size"] = 1  # type: ignore[index]


def test_select_models_keeps_order_and_drops_duplicates() -> None:
    chosen = registry.select_models(["whisper-large-v3", "fluid-speech-pro", "whisper-large-v3"])
    assert [e.key for e in chosen] == ["whisper-large-v3", "fluid-speech-pro"]


def test_unknown_key_lists_the_valid_keys() -> None:
    with pytest.raises(CompareError) as caught:
        registry.select_models(["whisper-large-v3", "nope"])
    assert caught.value.code == UNKNOWN_MODEL
    assert caught.value.exit_code == 2
    assert all(key in caught.value.message for key in DEFAULT_KEYS)


def test_the_baseline_is_not_a_candidate() -> None:
    with pytest.raises(CompareError) as caught:
        registry.select_models(["parakeet-tdt-0.6b-v3-int8"])
    assert caught.value.code == UNKNOWN_MODEL
    assert "baseline" in caught.value.message


def test_six_models_is_too_many() -> None:
    with pytest.raises(CompareError) as caught:
        registry.select_models([*DEFAULT_KEYS, "parakeet-tdt-0.6b-v3-int8"])
    assert caught.value.code == TOO_MANY_MODELS
    assert caught.value.exit_code == 2
    assert "at most 5 candidates besides the baseline" in caught.value.message


def test_parse_models_option() -> None:
    assert registry.parse_models_option(None) is None
    assert registry.parse_models_option(" , ") is None
    assert registry.parse_models_option("a, b,,c") == ["a", "b", "c"]


def test_library_versions_reports_missing_packages_as_none(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_version(name: str) -> str:
        if name == "onnxruntime":
            raise metadata.PackageNotFoundError(name)
        return "1.2.3"

    monkeypatch.setattr(registry.metadata, "version", fake_version)
    entry = registry.REGISTRY["fluid-speech-pro"]
    assert registry.library_versions(entry) == {"sherpa-onnx": "1.2.3", "onnxruntime": None}
    assert set(registry.library_versions(registry.REGISTRY["qwen3-asr-1.7b"])) == {
        "transformers",
        "torch",
        "torchaudio",
        "accelerate",
        "tokenizers",
    }


def test_cli_imports_without_the_compare_extra() -> None:
    code = (
        "import sys\n"
        "for name in ('huggingface_hub', 'torch', 'transformers', 'faster_whisper'):\n"
        "    sys.modules[name] = None\n"
        "import voiceintake.cli\n"
        "from voiceintake.compare import commands, fetch, registry\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)  # noqa: S603 -- fixed code string, our own interpreter
    assert result.returncode == 0, result.stderr
