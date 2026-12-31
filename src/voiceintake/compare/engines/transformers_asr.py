# SPDX-License-Identifier: AGPL-3.0-or-later
"""Qwen3-ASR and Granite Speech through transformers on the CPU, float32, greedy (design D5, row 32)."""

import importlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from voiceintake.compare.cuts import slice_cuts
from voiceintake.compare.engines.base import Cut, CutResult

MAX_NEW_TOKENS = 256  # a constant, not a setting (row 32): a cut that reaches it keeps its text and is flagged
ASR_TEXT_TAG = "<asr_text>"
GRANITE_PROMPT = "<|audio|>transcribe the speech with proper punctuation and capitalization."


def _import(name: str) -> Any:
    return importlib.import_module(name)


def strip_asr_prefix(text: str) -> str:
    """Drop Qwen3-ASR's `language … <asr_text>` prefix, if any."""
    _, tag, rest = text.partition(ASR_TEXT_TAG)
    return (rest if tag else text).strip()


class QwenCutEngine:
    """Decoding keys read from `decoding`: language (default "English")."""

    def __init__(self, key: str, model_dir: Path, threads: int, decoding: Mapping[str, object]) -> None:
        self.key = key
        self._language = str(decoding.get("language", "English"))
        torch: Any = _import("torch")
        transformers: Any = _import("transformers")
        torch.set_num_threads(threads)
        self._torch = torch
        self._processor: Any = transformers.AutoProcessor.from_pretrained(str(model_dir))
        self._model: Any = transformers.AutoModelForMultimodalLM.from_pretrained(
            str(model_dir), torch_dtype=torch.float32, device_map="cpu"
        ).eval()

    def transcribe_cuts(self, audio: np.ndarray, cuts: Sequence[Cut]) -> list[CutResult]:
        results: list[CutResult] = []
        for samples in slice_cuts(audio, cuts):
            if samples.size == 0:
                results.append(CutResult(text=""))
                continue
            inputs = self._processor.apply_transcription_request(audio=samples, language=self._language).to(
                self._model.device, self._model.dtype
            )
            with self._torch.inference_mode():
                ids = self._model.generate(**inputs, max_new_tokens=MAX_NEW_TOKENS, do_sample=False)
            new = ids[:, inputs["input_ids"].shape[1] :]
            text = self._processor.decode(new, return_format="transcription_only")[0]
            results.append(CutResult(text=strip_asr_prefix(text), truncated=int(new.shape[1]) >= MAX_NEW_TOKENS))
        return results

    def close(self) -> None:
        self._model = None
        self._processor = None


class GraniteCutEngine:
    """Decoding keys read from `decoding`: prompt (default: the model's ASR prompt), num_beams (default 1)."""

    def __init__(self, key: str, model_dir: Path, threads: int, decoding: Mapping[str, object]) -> None:
        self.key = key
        self._num_beams = int(str(decoding.get("num_beams", 1)))
        torch: Any = _import("torch")
        transformers: Any = _import("transformers")
        torch.set_num_threads(threads)
        self._torch = torch
        self._processor: Any = transformers.AutoProcessor.from_pretrained(str(model_dir))
        self._tokenizer: Any = self._processor.tokenizer
        self._model: Any = transformers.AutoModelForSpeechSeq2Seq.from_pretrained(
            str(model_dir), torch_dtype=torch.float32, device_map="cpu"
        ).eval()
        self._prompt: str = self._tokenizer.apply_chat_template(
            [{"role": "user", "content": str(decoding.get("prompt", GRANITE_PROMPT))}],
            tokenize=False,
            add_generation_prompt=True,
        )

    def transcribe_cuts(self, audio: np.ndarray, cuts: Sequence[Cut]) -> list[CutResult]:
        results: list[CutResult] = []
        for samples in slice_cuts(audio, cuts):
            if samples.size == 0:
                results.append(CutResult(text=""))
                continue
            wav = self._torch.from_numpy(samples).unsqueeze(0)
            inputs = self._processor(self._prompt, wav, device="cpu", return_tensors="pt")
            with self._torch.inference_mode():
                out = self._model.generate(
                    **inputs, max_new_tokens=MAX_NEW_TOKENS, do_sample=False, num_beams=self._num_beams
                )
            new = out[:, inputs["input_ids"].shape[-1] :]
            text = self._tokenizer.batch_decode(new, add_special_tokens=False, skip_special_tokens=True)[0]
            results.append(CutResult(text=text.strip(), truncated=int(new.shape[1]) >= MAX_NEW_TOKENS))
        return results

    def close(self) -> None:
        self._model = None
        self._processor = None
