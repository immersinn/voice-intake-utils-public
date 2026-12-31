# SPDX-License-Identifier: AGPL-3.0-or-later
"""The adapters with their libraries replaced at the import seam: no model, no extra, no network."""

import importlib
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from voiceintake.compare.engines import factory, sherpa, transformers_asr, whisper
from voiceintake.compare.engines.base import Cut
from voiceintake.compare.errors import ENGINE_ERROR, MODEL_NOT_CACHED, CompareError
from voiceintake.stt.parakeet import RawResult

RATE = 16000
AUDIO = np.zeros(10 * RATE, dtype=np.float32)
CUTS = [Cut(0, 1.0, 3.0), Cut(1, 4.0, 4.5)]


# --- sherpa ---------------------------------------------------------------------------------------------------------


def _touch(directory: Path, *names: str) -> Path:
    for name in names:
        (directory / name).write_bytes(b"")
    return directory


PARAKEET_FILES = ("encoder.onnx", "encoder.weights", "decoder.onnx", "joiner.onnx", "tokens.txt")
FLUID_FILES = (
    "encoder-model.onnx",
    "encoder-model.onnx.data",
    "decoder.onnx",
    "decoder.onnx.data",
    "joiner.onnx",
    "joiner.onnx.data",
    "vocab.txt",
)


@pytest.mark.parametrize(
    ("files", "encoder", "tokens"),
    [(PARAKEET_FILES, "encoder.onnx", "tokens.txt"), (FLUID_FILES, "encoder-model.onnx", "vocab.txt")],
)
def test_find_model_files(tmp_path: Path, files: tuple[str, ...], encoder: str, tokens: str) -> None:
    paths = sherpa.find_model_files(_touch(tmp_path, *files))
    assert (paths.encoder.name, paths.tokens.name) == (encoder, tokens)
    assert paths.decoder.name == "decoder.onnx"
    assert paths.joiner.name == "joiner.onnx"


@pytest.mark.parametrize("missing", ["encoder.weights", "decoder.onnx", "joiner.onnx", "tokens.txt"])
def test_find_model_files_missing(tmp_path: Path, missing: str) -> None:
    _touch(tmp_path, *[f for f in PARAKEET_FILES if f != missing])
    with pytest.raises(CompareError) as err:
        sherpa.find_model_files(tmp_path)
    assert err.value.code == MODEL_NOT_CACHED


@pytest.mark.parametrize("missing", ["decoder.onnx.data", "joiner.onnx.data"])
def test_find_model_files_fluid_needs_the_decoder_and_joiner_weights(tmp_path: Path, missing: str) -> None:
    _touch(tmp_path, *[f for f in FLUID_FILES if f != missing])
    with pytest.raises(CompareError) as err:
        sherpa.find_model_files(tmp_path)
    assert err.value.code == MODEL_NOT_CACHED
    assert missing in err.value.message


def test_find_model_files_no_encoder(tmp_path: Path) -> None:
    with pytest.raises(CompareError) as err:
        sherpa.find_model_files(tmp_path)
    assert err.value.code == MODEL_NOT_CACHED
    assert "encoder.onnx" in err.value.message


class FakeRecognizer:
    def __init__(self, paths: Any, threads: int) -> None:
        self.paths = paths
        self.threads = threads
        self.lengths: list[int] = []

    def recognize(self, samples: np.ndarray) -> RawResult:
        self.lengths.append(len(samples))
        return RawResult(text=" ab cd ", tokens=("▁a", "b", "▁cd"), timestamps=(0.1, 0.2, 0.5))


def test_sherpa_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sherpa, "SherpaRecognizer", FakeRecognizer)
    engine = sherpa.SherpaCutEngine("fp32", _touch(tmp_path, *PARAKEET_FILES), 7, {})
    recognizer: Any = engine._recognizer
    assert recognizer.threads == 7
    assert recognizer.paths.encoder.name == "encoder.onnx"
    results = engine.transcribe_cuts(AUDIO, [*CUTS, Cut(2, 20.0, 21.0)])
    assert recognizer.lengths == [2 * RATE, RATE // 2]
    first = results[0]
    assert first.text == "ab cd"
    assert first.words is not None
    # words are offset to whole-recording time: cut start 1.0, last word ends at the cut's end (2 s long)
    assert [(w.start, w.end, w.text) for w in first.words] == [(1.1, 1.5, "ab"), (1.5, 3.0, "cd")]
    assert first.avg_logprob is None
    assert first.no_speech_prob is None
    assert not first.truncated
    assert results[2].text == ""  # a cut beyond the audio is an empty result, kept
    engine.close()
    with pytest.raises(RuntimeError):
        engine.transcribe_cuts(AUDIO, CUTS)


# --- whisper --------------------------------------------------------------------------------------------------------


def _segment(text: str, words: list[tuple[float, float, str]] | None, logprob: float, nsp: float) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        words=None if words is None else [SimpleNamespace(start=s, end=e, word=w) for s, e, w in words],
        avg_logprob=logprob,
        no_speech_prob=nsp,
    )


class FakeWhisperModel:
    instances: list[FakeWhisperModel] = []

    def __init__(self, path: str, **kwargs: Any) -> None:
        self.path = path
        self.init_kwargs = kwargs
        self.calls: list[tuple[int, dict[str, Any]]] = []
        FakeWhisperModel.instances.append(self)

    def transcribe(self, samples: np.ndarray, **kwargs: Any) -> tuple[Any, None]:
        self.calls.append((len(samples), kwargs))
        if len(self.calls) == 2:
            return iter([]), None
        segs = [
            _segment(" hello", [(0.0, 0.4, " hel"), (0.4, 0.9, "lo "), (0.9, 1.0, " ")], -0.2, 0.1),
            _segment("world ", None, -0.4, 0.3),
        ]
        return iter(segs), None


@pytest.fixture
def fake_faster_whisper(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeWhisperModel.instances = []
    module = SimpleNamespace(WhisperModel=FakeWhisperModel)
    monkeypatch.setattr(whisper, "_import", lambda name: module if name == "faster_whisper" else None)


def test_whisper_engine(fake_faster_whisper: None, tmp_path: Path) -> None:
    engine = whisper.WhisperCutEngine("w", tmp_path, 5, {})
    model = FakeWhisperModel.instances[0]
    assert model.path == str(tmp_path)
    assert model.init_kwargs == {"device": "cpu", "compute_type": "float32", "cpu_threads": 5}
    results = engine.transcribe_cuts(AUDIO, [*CUTS, Cut(2, 20.0, 21.0)])
    assert model.calls[0] == (
        2 * RATE,
        {
            "language": "en",
            "beam_size": 5,
            "temperature": 0,
            "condition_on_previous_text": False,
            "vad_filter": False,
            "word_timestamps": True,
        },
    )
    first = results[0]
    assert first.text == "hello world"
    assert first.words is not None
    assert [(w.start, w.end, w.text) for w in first.words] == [(1.0, 1.4, "hel"), (1.4, 1.9, "lo")]
    assert first.avg_logprob == pytest.approx(-0.3)
    assert first.no_speech_prob == 0.3
    assert results[1].text == ""  # the model returned nothing: an empty result, not dropped
    assert results[1].words == ()
    assert results[1].avg_logprob is None
    assert results[1].no_speech_prob is None
    assert len(results) == 3
    assert results[2].text == ""
    assert len(model.calls) == 2  # the cut beyond the audio is not sent to the model
    engine.close()


def test_whisper_decoding_override_and_no_word_timestamps(fake_faster_whisper: None, tmp_path: Path) -> None:
    engine = whisper.WhisperCutEngine("w", tmp_path, 1, {"beam_size": 1, "word_timestamps": False, "other": 3})
    result = engine.transcribe_cuts(AUDIO, CUTS[:1])[0]
    kwargs = FakeWhisperModel.instances[0].calls[0][1]
    assert kwargs["beam_size"] == 1
    assert kwargs["word_timestamps"] is False
    assert "other" not in kwargs
    assert result.words is None


# --- transformers ---------------------------------------------------------------------------------------------------


class FakeBatch(dict):
    def to(self, *args: Any) -> FakeBatch:
        self.moved = args  # type: ignore[attr-defined]
        return self


class FakeTorch:
    float32 = "float32"

    def __init__(self) -> None:
        self.threads: int | None = None

    def set_num_threads(self, n: int) -> None:
        self.threads = n

    def inference_mode(self) -> Any:
        return nullcontext()

    @staticmethod
    def from_numpy(a: np.ndarray) -> np.ndarray:
        return a

    @staticmethod
    def unsqueeze(a: np.ndarray) -> np.ndarray:
        return a[None]


def _install(monkeypatch: pytest.MonkeyPatch, torch: Any, transformers: Any) -> None:
    modules = {"torch": torch, "transformers": transformers}
    monkeypatch.setattr(transformers_asr, "_import", lambda name: modules[name])


PROMPT_LEN = 4


class FakeModel:
    device = "cpu"
    dtype = "float32"

    def __init__(self, new_lengths: list[int]) -> None:
        self.new_lengths = new_lengths
        self.calls: list[dict[str, Any]] = []

    def eval(self) -> FakeModel:
        return self

    def generate(self, **kwargs: Any) -> np.ndarray:
        self.calls.append(kwargs)
        n = self.new_lengths[len(self.calls) - 1]
        return np.ones((1, PROMPT_LEN + n), dtype=np.int64)


def test_strip_asr_prefix() -> None:
    assert strip_prefix("language English<asr_text>Hello there.") == "Hello there."
    assert strip_prefix("  plain text ") == "plain text"
    assert strip_prefix("language None<asr_text>") == ""


def strip_prefix(text: str) -> str:
    return transformers_asr.strip_asr_prefix(text)


def test_qwen_engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    torch = FakeTorch()
    model = FakeModel([10, 255, 256])
    processor = MagicMock()
    requests: list[dict[str, Any]] = []

    def request(**kwargs: Any) -> FakeBatch:
        requests.append(kwargs)
        return FakeBatch(input_ids=np.zeros((1, PROMPT_LEN)))

    processor.apply_transcription_request.side_effect = request
    processor.decode.return_value = ["language English<asr_text> Hi there. "]
    transformers = SimpleNamespace(
        AutoProcessor=SimpleNamespace(from_pretrained=MagicMock(return_value=processor)),
        AutoModelForMultimodalLM=SimpleNamespace(from_pretrained=MagicMock(return_value=model)),
    )
    _install(monkeypatch, torch, transformers)
    engine = transformers_asr.QwenCutEngine("q", tmp_path, 3, {})
    assert torch.threads == 3
    transformers.AutoModelForMultimodalLM.from_pretrained.assert_called_once_with(
        str(tmp_path), torch_dtype="float32", device_map="cpu"
    )
    results = engine.transcribe_cuts(AUDIO, [*CUTS, Cut(2, 5.0, 6.0), Cut(3, 20.0, 21.0)])
    assert [r.truncated for r in results] == [False, False, True, False]
    assert [r.text for r in results] == ["Hi there."] * 3 + [""]
    assert all(r.words is None for r in results)
    assert [r["language"] for r in requests] == ["English"] * 3
    assert [len(r["audio"]) for r in requests] == [2 * RATE, RATE // 2, RATE]
    assert {c["max_new_tokens"] for c in model.calls} == {256}
    assert not any(c["do_sample"] for c in model.calls)
    assert "context" not in requests[0]
    # the new-token slice excludes the prompt
    assert processor.decode.call_args_list[0].args[0].shape == (1, 10)
    engine.close()


def test_qwen_language_from_decoding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    processor = MagicMock()
    processor.apply_transcription_request.return_value = FakeBatch(input_ids=np.zeros((1, PROMPT_LEN)))
    processor.decode.return_value = ["x"]
    transformers = SimpleNamespace(
        AutoProcessor=SimpleNamespace(from_pretrained=lambda p: processor),
        AutoModelForMultimodalLM=SimpleNamespace(from_pretrained=lambda p, **k: FakeModel([1])),
    )
    _install(monkeypatch, FakeTorch(), transformers)
    transformers_asr.QwenCutEngine("q", tmp_path, 1, {"language": "French"}).transcribe_cuts(AUDIO, CUTS[:1])
    assert processor.apply_transcription_request.call_args.kwargs["language"] == "French"


def test_granite_engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class FakeGraniteTorch(FakeTorch):
        @staticmethod
        def from_numpy(a: np.ndarray) -> Any:
            return SimpleNamespace(unsqueeze=lambda dim: a[None])

    torch = FakeGraniteTorch()
    model = FakeModel([5, 256, 3])
    tokenizer = MagicMock()
    tokenizer.apply_chat_template.return_value = "PROMPT"
    tokenizer.batch_decode.return_value = [" granite text "]
    processor = MagicMock(tokenizer=tokenizer)
    processor.return_value = {"input_ids": np.zeros((1, PROMPT_LEN))}
    transformers = SimpleNamespace(
        AutoProcessor=SimpleNamespace(from_pretrained=MagicMock(return_value=processor)),
        AutoModelForSpeechSeq2Seq=SimpleNamespace(from_pretrained=MagicMock(return_value=model)),
    )
    _install(monkeypatch, torch, transformers)
    engine = transformers_asr.GraniteCutEngine("g", tmp_path, 9, {})
    assert torch.threads == 9
    messages = tokenizer.apply_chat_template.call_args.args[0]
    assert messages == [{"role": "user", "content": transformers_asr.GRANITE_PROMPT}]
    assert tokenizer.apply_chat_template.call_args.kwargs == {"tokenize": False, "add_generation_prompt": True}
    results = engine.transcribe_cuts(AUDIO, [*CUTS, Cut(2, 5.0, 6.0), Cut(3, 20.0, 21.0)])
    assert [r.truncated for r in results] == [False, True, False, False]
    assert [r.text for r in results] == ["granite text"] * 3 + [""]
    assert {(c["max_new_tokens"], c["num_beams"], c["do_sample"]) for c in model.calls} == {(256, 1, False)}
    assert processor.call_args.args[0] == "PROMPT"
    assert processor.call_args.kwargs == {"device": "cpu", "return_tensors": "pt"}
    engine.close()


def test_granite_decoding_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tokenizer = MagicMock()
    processor = MagicMock(tokenizer=tokenizer)
    transformers = SimpleNamespace(
        AutoProcessor=SimpleNamespace(from_pretrained=lambda p: processor),
        AutoModelForSpeechSeq2Seq=SimpleNamespace(from_pretrained=lambda p, **k: FakeModel([1])),
    )
    _install(monkeypatch, FakeTorch(), transformers)
    engine = transformers_asr.GraniteCutEngine("g", tmp_path, 1, {"prompt": "p", "num_beams": 2})
    assert tokenizer.apply_chat_template.call_args.args[0][0]["content"] == "p"
    assert engine._num_beams == 2


# --- factory --------------------------------------------------------------------------------------------------------


def test_max_cut_seconds() -> None:
    assert factory.max_cut_seconds(factory.LIB_WHISPER) == 30.0
    assert factory.max_cut_seconds(factory.LIB_SHERPA) >= 30.0
    assert factory.max_cut_seconds(factory.LIB_GRANITE) == 120.0
    with pytest.raises(CompareError) as err:
        factory.max_cut_seconds("nope")
    assert err.value.code == ENGINE_ERROR


def test_load_engine_dispatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[tuple[str, str, int]] = []

    def stub(cls_name: str) -> Any:
        def build(key: str, model_dir: Path, threads: int, decoding: Any) -> Any:
            seen.append((cls_name, key, threads))
            return cls_name

        return build

    monkeypatch.setattr(sherpa, "SherpaCutEngine", stub("sherpa"))
    monkeypatch.setattr(whisper, "WhisperCutEngine", stub("whisper"))
    monkeypatch.setattr(transformers_asr, "QwenCutEngine", stub("qwen"))
    monkeypatch.setattr(transformers_asr, "GraniteCutEngine", stub("granite"))
    got = [
        factory.load_engine(lib, "k", tmp_path, 2, {})
        for lib in (factory.LIB_SHERPA, factory.LIB_WHISPER, factory.LIB_QWEN, factory.LIB_GRANITE)
    ]
    assert got == ["sherpa", "whisper", "qwen", "granite"]
    assert seen[0] == ("sherpa", "k", 2)
    with pytest.raises(CompareError) as err:
        factory.load_engine("nope", "k", tmp_path, 2, {})
    assert err.value.code == ENGINE_ERROR


def test_modules_import_without_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI and `make check` sync without the compare extra: nothing but the adapters' constructors may need it."""
    for blocked in ("torch", "transformers", "faster_whisper", "ctranslate2", "accelerate"):
        monkeypatch.setitem(sys.modules, blocked, None)
    names = [
        "voiceintake.compare.cuts",
        "voiceintake.compare.engines.factory",
        "voiceintake.compare.engines.sherpa",
        "voiceintake.compare.engines.whisper",
        "voiceintake.compare.engines.transformers_asr",
    ]
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    for name in names:
        importlib.import_module(name)


@pytest.mark.parametrize("module", [whisper, transformers_asr])
def test_import_seam_imports_by_name(module: Any) -> None:
    assert module._import("json").__name__ == "json"
